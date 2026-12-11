"""Live stream lifecycle manager.

One runtime per monitored stream. The runtime owns FFmpeg segment capture, the
chat monitor, the pulse detector and a serial clip worker. All durable state is
in SQLite so the dashboard can be rebuilt after a backend restart.

Design rules enforced here:

* Status is only ``CONNECTED`` after FFmpeg produced a complete segment.
* Pause stops auto-clipping but keeps capture and chat alive.
* Stop/Disconnect end capture but never delete generated clips.
* Auto clips wait for post-event footage and are rejected when the range is
  already covered, so a spike can never create an incomplete duplicate.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.config import settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.security import validate_source_url
from app.db.models import (
    ChatActivityEvent,
    Clip,
    Job,
    LiveClip,
    LiveStreamSession,
    ViralMomentDetection,
    utcnow,
)
from app.db.session import session_scope
from app.schemas.live import (
    LiveChatPoint,
    LiveClipOut,
    LiveDashboardOut,
    LiveEventOut,
    LiveMomentOut,
    LivePlatformInfo,
    LivePlatformsOut,
    LiveSessionOut,
)
from app.services.decision_log import record_decision_event
from app.services.detection_config import resolve_sensitivity_level
from app.services.live.base import ChatMessage, PlatformAdapter, StreamInfo
from app.services.media_urls import clip_video_url, live_clip_thumbnail_url, live_clip_video_url
from app.services.live.chat_monitor import LiveChatMonitor
from app.services.live.chat_pulse import PulseScore
from app.services.live.clip_generator import (
    DuplicateClipError,
    LiveClipGenerator,
    OverlappingClipError,
)
from app.services.live.hls import HlsLiveAdapter
from app.services.live.live_signals import LiveSignalSampler
from app.services.live.resolve import is_hls_url, is_twitch_url, is_youtube_url
from app.services.live.rolling_buffer import (
    IncompleteBufferError,
    RollingBufferManager,
    reap_stale_captures,
)
from app.services.live.twitch_live import TwitchLiveAdapter
from app.services.live.youtube_live import YouTubeLiveAdapter

logger = get_logger("services.live.manager")

ACTIVE_STATES = ("CONNECTING", "CONNECTED", "PAUSED", "RECONNECTING")
FINAL_STATES = ("STOPPED", "DISCONNECTED", "FAILED")
PLATFORM_LABELS = {"youtube": "YouTube", "twitch": "Twitch", "hls": "Direct HLS"}
ADAPTERS: tuple[PlatformAdapter, ...] = (YouTubeLiveAdapter(), TwitchLiveAdapter(), HlsLiveAdapter())


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def detect_platform(url: str) -> str | None:
    if is_youtube_url(url):
        return "youtube"
    if is_twitch_url(url):
        return "twitch"
    if is_hls_url(url):
        return "hls"
    return None


def adapter_for(platform: str) -> PlatformAdapter:
    for adapter in ADAPTERS:
        if adapter.platform == platform:
            return adapter
    raise ValidationError(
        f"Unsupported live platform: {platform}",
        hint="Use a YouTube live URL, a Twitch channel URL, or a direct .m3u8 manifest.",
        code="LIVE_PLATFORM_UNSUPPORTED",
    )


def default_config() -> dict[str, Any]:
    return {
        "auto_clip": settings.live_auto_clip_default,
        "pre_event_sec": settings.live_pre_event_sec,
        "post_event_sec": settings.live_post_event_sec,
        "min_viral_score": settings.live_min_viral_score,
        "sensitivity": settings.live_sensitivity,
        "sensitivity_level": settings.live_sensitivity_level,
        "segment_sec": settings.live_segment_sec,
        "buffer_seconds": settings.live_buffer_seconds,
        "cooldown_sec": settings.live_spike_cooldown_sec,
        "merge_sec": settings.live_spike_merge_sec,
    }


def _normalize_live_config(config: dict[str, Any]) -> dict[str, Any]:
    """Backfill sensitivity level for configs written before it existed."""

    config = dict(config)
    if "sensitivity_level" not in config:
        config["sensitivity_level"] = resolve_sensitivity_level(
            None, config.get("sensitivity", settings.live_sensitivity), "balanced"
        )
    else:
        config["sensitivity_level"] = resolve_sensitivity_level(
            config["sensitivity_level"], None, "balanced"
        )
    return config


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


@dataclass
class _Runtime:
    session_id: str
    platform: str
    url: str
    epoch: datetime
    config: dict[str, Any]
    status: str = "CONNECTING"
    error: str | None = None
    hint: str | None = None
    info: StreamInfo | None = None
    buffer: RollingBufferManager | None = None
    chat: LiveChatMonitor | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    clip_thread: threading.Thread | None = None
    # Bounded so a burst of spikes cannot build an unbounded backlog. When it
    # fills, lower-scoring moments are skipped in favour of newer/hotter ones.
    clip_queue: queue.Queue = field(
        default_factory=lambda: queue.Queue(maxsize=settings.live_clip_queue_maxsize)
    )
    dropped_moments: int = 0
    last_moment_to_clip_ms: float | None = None
    # Serializes moment and manual generation so two workers never write the
    # same buffered range or race the duplicate guard.
    clip_lock: threading.Lock = field(default_factory=threading.Lock)
    auto_clip: bool = True
    # Earliest offset needed by any PENDING/PROCESSING moment. Cleanup keeps
    # this range even while the serial worker is busy with another clip.
    pending_protect: float | None = None
    protect_from: float | None = None
    last_auto_at: float | None = None
    reconnects: int = 0


class LiveStreamManager:
    def __init__(self) -> None:
        self._runtimes: dict[str, _Runtime] = {}
        self._lock = threading.RLock()
        self._started = False

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        try:
            reaped = reap_stale_captures()
            if reaped:
                logger.warning("Reaped %d orphaned FFmpeg capture(s) from a previous run", reaped)
        except Exception:
            logger.exception("Could not reap stale live captures")
        try:
            self._recover_sessions()
        except Exception:
            logger.exception("Could not recover live sessions")

    def shutdown(self) -> None:
        self._started = False
        with self._lock:
            runtimes = list(self._runtimes.values())
        for runtime in runtimes:
            runtime.stop_event.set()
            if runtime.chat is not None:
                runtime.chat.stop()
            runtime.clip_queue.put(None)
            if runtime.thread is not None:
                runtime.thread.join(timeout=6)
            if runtime.clip_thread is not None:
                runtime.clip_thread.join(timeout=15)
            if runtime.buffer is not None:
                try:
                    runtime.buffer.stop()
                except Exception:
                    logger.debug("Buffer stop failed during shutdown", exc_info=True)
        with self._lock:
            self._runtimes.clear()

    def _recover_sessions(self) -> None:
        now = utcnow()
        to_resume: list[str] = []
        with session_scope() as db:
            rows = db.execute(
                select(LiveStreamSession).where(LiveStreamSession.status.in_(ACTIVE_STATES))
            ).scalars().all()
            for row in rows:
                heartbeat = _aware(row.last_heartbeat_at or row.updated_at)
                stale = heartbeat is None or (now - heartbeat) > timedelta(minutes=15)
                if stale:
                    row.status = "DISCONNECTED"
                    row.ended_at = now
                    row.hint = (
                        "The backend restarted while this stream was inactive. "
                        "Reconnect from the Live page; existing clips are safe."
                    )
                else:
                    row.status = "RECONNECTING"
                    to_resume.append(row.id)
        # A backend crash can leave a moment stuck in PROCESSING. Resumed
        # sessions get it queued again; offline sessions fail it with a real
        # error instead of leaving a spinner forever.
        resumed = set(to_resume)
        with session_scope() as db:
            rows = db.execute(
                select(ViralMomentDetection).where(
                    ViralMomentDetection.status.in_(("PENDING", "PROCESSING"))
                )
            ).scalars().all()
            for moment in rows:
                if moment.session_id in resumed:
                    if moment.status == "PROCESSING":
                        moment.status = "PENDING"
                elif moment.status == "PROCESSING":
                    moment.status = "FAILED"
                    moment.error = (
                        "The backend restarted before this moment could be clipped. "
                        "Reconnect and clip it manually if the footage is still needed."
                    )
        for session_id in to_resume:
            self._start_runtime(session_id)
        logger.info("Live session recovery complete (%d resumed)", len(to_resume))

    # ------------------------------------------------------------------
    # Runtime lookup
    # ------------------------------------------------------------------

    def _runtime(self, session_id: str) -> _Runtime | None:
        with self._lock:
            return self._runtimes.get(session_id)

    def _set_runtime(self, runtime: _Runtime) -> None:
        with self._lock:
            self._runtimes[runtime.session_id] = runtime

    def _drop_runtime(self, session_id: str) -> None:
        with self._lock:
            self._runtimes.pop(session_id, None)

    def _persist_session(self, session_id: str, **fields: Any) -> None:
        with session_scope() as db:
            row = db.get(LiveStreamSession, session_id)
            if row is None:
                return
            for key, value in fields.items():
                setattr(row, key, value)

    # ------------------------------------------------------------------
    # Session creation
    # ------------------------------------------------------------------

    def create_session(self, db, payload) -> LiveSessionOut:
        if not settings.live_enabled:
            raise ConflictError(
                "Live clipping is disabled on this server.",
                hint="Set LIVE_ENABLED=true in backend/.env and restart.",
                code="LIVE_DISABLED",
            )
        url = (payload.url or "").strip()
        validate_source_url(url)
        platform = (payload.platform or detect_platform(url) or "").lower() or None
        if platform is None:
            raise ValidationError(
                "Could not detect a live platform from that URL.",
                hint=(
                    "Paste a YouTube live URL, a Twitch channel URL, or a direct .m3u8 URL. "
                    "Arbitrary video pages are not supported for live capture."
                ),
                code="LIVE_PLATFORM_UNKNOWN",
            )
        adapter_for(platform)
        adapter = adapter_for(platform)
        if not adapter.matches(url) and platform != "hls":
            raise ValidationError(
                f"That URL does not look like a {PLATFORM_LABELS.get(platform, platform)} live URL.",
                hint="Check the URL or choose the correct platform.",
                code="LIVE_URL_MISMATCH",
            )

        active = int(
            db.scalar(
                select(func.count(LiveStreamSession.id)).where(
                    LiveStreamSession.user_id == "local",
                    LiveStreamSession.status.in_(ACTIVE_STATES),
                )
            )
            or 0
        )
        if active >= settings.live_max_sessions:
            raise ConflictError(
                f"At most {settings.live_max_sessions} live session(s) can run at once.",
                hint="Stop an existing session before connecting another stream.",
                code="LIVE_SESSION_LIMIT",
            )

        config = default_config()
        if payload.config is not None:
            config.update(payload.config.model_dump(exclude_unset=True))
        config = _normalize_live_config(config)
        if config["pre_event_sec"] + config["post_event_sec"] > config["buffer_seconds"]:
            raise ValidationError(
                "The pre/post-event window must fit inside the rolling buffer.",
                hint="Increase the buffer or reduce the pre/post-event seconds.",
                code="LIVE_BUFFER_WINDOW",
            )

        row = LiveStreamSession(
            id=_new_id("lvs"),
            user_id="local",
            url=url,
            platform=platform,
            title=f"{PLATFORM_LABELS.get(platform, platform)} live",
            status="CONNECTING",
            chat_status="PENDING",
            config_json=config,
            stats_json={"chat_available": False},
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        self._start_runtime(row.id)
        return self.session_out(row)

    def _start_runtime(self, session_id: str) -> None:
        with self._lock:
            if session_id in self._runtimes:
                return
            with session_scope() as db:
                row = db.get(LiveStreamSession, session_id)
                if row is None or row.status in FINAL_STATES:
                    return
                config = _normalize_live_config({**default_config(), **(row.config_json or {})})
                # Resuming after a backend restart keeps the original stream
                # epoch so chat offsets, buffer timestamps and clip ranges stay
                # continuous instead of jumping back to zero.
                started_at = _aware(row.started_at) if row.started_at is not None else None
                runtime = _Runtime(
                    session_id=session_id,
                    platform=row.platform,
                    url=row.url,
                    epoch=started_at or utcnow(),
                    config=config,
                    status="CONNECTING",
                )
                runtime.auto_clip = bool(config.get("auto_clip", True)) and row.status != "PAUSED"
            runtime.thread = threading.Thread(
                target=self._run, args=(runtime,), name=f"live-session-{session_id}", daemon=True
            )
            runtime.clip_thread = threading.Thread(
                target=self._clip_worker,
                args=(runtime,),
                name=f"live-clips-{session_id}",
                daemon=True,
            )
            self._runtimes[session_id] = runtime
        runtime.clip_thread.start()
        runtime.thread.start()

    # ------------------------------------------------------------------
    # Main runtime
    # ------------------------------------------------------------------

    def _run(self, runtime: _Runtime) -> None:
        session_id = runtime.session_id
        try:
            self._persist_session(session_id, status="CONNECTING", error=None, error_code=None, hint=None)
            adapter = adapter_for(runtime.platform)
            info = adapter.resolve(runtime.url)
            runtime.info = info

            title = (info.title or "").strip() or f"{PLATFORM_LABELS.get(runtime.platform, runtime.platform)} live"
            chat_note = None
            if not info.chat_available:
                chat_note = "; ".join(info.warnings) or "Live chat is not available for this stream."
            self._persist_session(
                session_id,
                title=title[:300],
                stream_title=title[:300],
                thumbnail_url=info.thumbnail_url,
                preview_url=info.preview_url,
                resolved_url=info.hls_url,
                chat_status="PENDING" if info.chat_available else "UNAVAILABLE",
                chat_error=None if info.chat_available else chat_note,
                stats_json={
                    "chat_available": bool(info.chat_available),
                    "chat_note": chat_note,
                    "platform_label": PLATFORM_LABELS.get(runtime.platform, runtime.platform),
                },
            )

            # Keep the runtime epoch. A fresh session uses the creation time; a
            # recovered session reuses its original start so timestamps do not
            # restart from zero after a backend restart.
            epoch = runtime.epoch or utcnow()
            runtime.epoch = epoch
            buffer = RollingBufferManager(
                session_id,
                info.input_urls,
                epoch=epoch,
                segment_sec=float(runtime.config["segment_sec"]),
                buffer_seconds=float(runtime.config["buffer_seconds"]),
                # Copy mode can only split on the source's keyframes, which are
                # usually 5-10s apart. The product promises 2-4s segments so
                # clip boundaries stay accurate, so live capture always
                # transcodes and forces a keyframe at every segment boundary.
                transcode=True,
            )
            runtime.buffer = buffer
            buffer.start()

            # Detection starts before the first finalized segment exists. Chat
            # connects in parallel and the media sampler polls the buffer, so
            # the first usable window is already covered when capture warms up.
            sampler = LiveSignalSampler(buffer)
            monitor = LiveChatMonitor(
                session_id,
                epoch=epoch,
                stop_event=runtime.stop_event,
                on_moment=lambda score: self._on_moment(runtime, score),
                on_status=lambda status, error: self._on_chat_status(runtime, status, error),
                sensitivity_level=runtime.config.get("sensitivity_level"),
                signal_sampler=sampler,
            )
            monitor.detector.configure(
                sensitivity=float(runtime.config["sensitivity"]),
                min_score=float(runtime.config["min_viral_score"]),
                cooldown_sec=float(runtime.config["cooldown_sec"]),
                merge_sec=float(runtime.config["merge_sec"]),
                sensitivity_level=runtime.config.get("sensitivity_level"),
            )
            source = None
            if info.chat_available:
                try:
                    source = adapter.create_chat(info, epoch=epoch, stop_event=runtime.stop_event)
                except Exception:
                    logger.warning("Could not attach live chat for %s", session_id, exc_info=True)
            if source is not None:
                self._seed_chat(runtime, monitor)
            else:
                note = chat_note or "No live chat id was found; audio/visual detection remains active."
                monitor.set_status("UNAVAILABLE", note)
                self._persist_session(
                    session_id,
                    chat_status="UNAVAILABLE",
                    chat_error=note,
                )
            runtime.chat = monitor
            monitor.start(source)

            if not self._wait_for_first_segment(runtime):
                raise AppError(
                    "The stream did not produce a playable segment.",
                    detail=buffer.last_error,
                    hint=(
                        "Check that the stream is still live and public. "
                        "DRM-protected and members-only streams are not supported."
                    ),
                    code="LIVE_CAPTURE_FAILED",
                )

            started = runtime.epoch
            runtime.status = "CONNECTED"
            self._persist_session(
                session_id,
                status="CONNECTED",
                started_at=started,
                ended_at=None,
                error=None,
                error_code=None,
                hint=None,
                last_heartbeat_at=started,
            )
            logger.info("Live session %s connected (%s)", session_id, runtime.platform)
            # Pending moments are durable DB rows, so a backend restart or a
            # manual reconnect resumes automatic clipping without a new spike.
            # Requeue only after capture is producing segments: the clip worker
            # treats a missing buffer as a hard failure.
            try:
                self._requeue_moments(runtime)
            except Exception:
                logger.exception("Could not requeue pending moments for %s", session_id)
            self._supervise(runtime)
        except AppError as exc:
            runtime.status = "FAILED"
            self._persist_session(
                session_id,
                status="FAILED",
                error=exc.message,
                error_code=exc.code,
                hint=exc.hint,
                ended_at=utcnow(),
                chat_status="ERROR",
                chat_error=exc.message,
            )
            logger.warning("Live session %s failed: %s", session_id, exc.message)
            self._fail_pending_moments(session_id, exc.message)
        except Exception as exc:  # pragma: no cover - defensive
            runtime.status = "FAILED"
            self._persist_session(
                session_id,
                status="FAILED",
                error="Live capture failed unexpectedly.",
                error_code="LIVE_INTERNAL_ERROR",
                hint=str(exc)[:500],
                ended_at=utcnow(),
            )
            logger.exception("Live session %s crashed", session_id)
            self._fail_pending_moments(session_id, "Live capture failed before this moment could be clipped.")
        finally:
            self._teardown(runtime, preserve_status=True)

    def _wait_for_first_segment(self, runtime: _Runtime) -> bool:
        buffer = runtime.buffer
        if buffer is None:
            return False
        deadline = time.time() + max(25.0, settings.live_segment_stall_sec)
        while time.time() < deadline and not runtime.stop_event.is_set():
            if buffer.latest_complete_end() is not None:
                return True
            if not buffer.is_alive() and buffer.last_error:
                return False
            time.sleep(0.5)
        return buffer.latest_complete_end() is not None

    def _teardown(self, runtime: _Runtime, *, preserve_status: bool = True) -> None:
        """Release capture resources. Never touches generated clips."""
        runtime.stop_event.set()
        if runtime.chat is not None:
            try:
                runtime.chat.stop()
            except Exception:
                logger.debug("Chat monitor stop failed", exc_info=True)
        if runtime.buffer is not None:
            try:
                runtime.buffer.stop()
            except Exception:
                logger.debug("Buffer stop failed", exc_info=True)
        runtime.clip_queue.put(None)
        if runtime.clip_thread is not None and runtime.clip_thread is not threading.current_thread():
            runtime.clip_thread.join(timeout=30)
        if runtime.buffer is not None:
            try:
                runtime.buffer.discard()
            except Exception:
                logger.debug("Buffer discard failed", exc_info=True)
        self._drop_runtime(runtime.session_id)

    def _seed_chat(self, runtime: _Runtime, monitor: LiveChatMonitor) -> None:
        with session_scope() as db:
            rows = db.execute(
                select(ChatActivityEvent)
                .where(ChatActivityEvent.session_id == runtime.session_id)
                .order_by(ChatActivityEvent.at.desc())
                .limit(400)
            ).scalars().all()
        messages = [
            ChatMessage(
                at=float(row.at),
                author=row.author or "",
                text=row.message or "",
                kind=row.kind or "message",
                emojis=list(row.emojis_json or []),
            )
            for row in reversed(rows)
        ]
        if messages:
            monitor.seed(messages)

    def _supervise(self, runtime: _Runtime) -> None:
        session_id = runtime.session_id
        while not runtime.stop_event.is_set():
            if runtime.stop_event.wait(settings.live_heartbeat_sec):
                break
            with session_scope() as db:
                row = db.get(LiveStreamSession, session_id)
                if row is None or row.status in FINAL_STATES:
                    break
                paused = row.status == "PAUSED"
            runtime.auto_clip = bool(runtime.config.get("auto_clip", True)) and not paused
            buffer = runtime.buffer
            if buffer is not None and not buffer.is_alive():
                self._reconnect_buffer(runtime)
                if runtime.stop_event.is_set():
                    break
            elif buffer is not None:
                stalled = buffer.stalled_for()
                if stalled is not None and stalled > settings.live_segment_stall_sec:
                    logger.warning(
                        "Live capture for %s stalled for %.0fs; restarting FFmpeg",
                        session_id,
                        stalled,
                    )
                    self._reconnect_buffer(runtime)
                    if runtime.stop_event.is_set():
                        break
            if buffer is not None:
                keep_from = runtime.protect_from
                if runtime.pending_protect is not None:
                    keep_from = (
                        runtime.pending_protect
                        if keep_from is None
                        else min(float(keep_from), runtime.pending_protect)
                    )
                try:
                    buffer.cleanup(keep_from=keep_from)
                except Exception:
                    logger.debug("Live buffer cleanup failed", exc_info=True)
            self._persist_stats(runtime)

    def _reconnect_buffer(self, runtime: _Runtime) -> None:
        buffer = runtime.buffer
        if buffer is None:
            return
        runtime.status = "RECONNECTING"
        self._persist_session(
            runtime.session_id,
            status="RECONNECTING",
            hint="Live capture dropped. Reconnecting automatically…",
        )
        delay = 2.0
        attempts = 0
        while not runtime.stop_event.is_set() and attempts < 8:
            attempts += 1
            runtime.reconnects += 1
            try:
                buffer.restart()
                if self._wait_for_first_segment(runtime):
                    runtime.status = "CONNECTED"
                    with session_scope() as db:
                        row = db.get(LiveStreamSession, runtime.session_id)
                        paused = bool(row and row.status == "PAUSED")
                    self._persist_session(
                        runtime.session_id,
                        status="PAUSED" if paused else "CONNECTED",
                        hint=None,
                        error=None,
                        last_heartbeat_at=utcnow(),
                    )
                    logger.info("Live capture reconnected for %s", runtime.session_id)
                    return
            except Exception as exc:
                logger.warning("Live reconnect attempt failed for %s: %s", runtime.session_id, exc)
            if runtime.stop_event.wait(delay):
                return
            delay = min(settings.live_reconnect_max_delay_sec, delay * 2)
        if not runtime.stop_event.is_set():
            runtime.status = "FAILED"
            self._persist_session(
                runtime.session_id,
                status="FAILED",
                error="Live capture could not be reconnected.",
                error_code="LIVE_RECONNECT_FAILED",
                hint="The stream may have ended. Existing clips are safe; reconnect when the stream is live.",
                ended_at=utcnow(),
            )
            self._fail_pending_moments(
                runtime.session_id,
                "Live capture could not be reconnected, so this moment was not clipped.",
            )

    def _persist_stats(self, runtime: _Runtime) -> None:
        buffer = runtime.buffer
        chat = runtime.chat
        now = utcnow()
        duration = max(0.0, now.timestamp() - runtime.epoch.timestamp())
        with session_scope() as db:
            row = db.get(LiveStreamSession, runtime.session_id)
            if row is None:
                return
            stats = dict(row.stats_json or {})
            if buffer is not None:
                stats.update(buffer.status())
            if chat is not None:
                stats.update(chat.stats())
            clip_count = int(
                db.scalar(
                    select(func.count(LiveClip.id)).where(LiveClip.session_id == runtime.session_id)
                )
                or 0
            )
            moment_count = int(
                db.scalar(
                    select(func.count(ViralMomentDetection.id)).where(
                        ViralMomentDetection.session_id == runtime.session_id
                    )
                )
                or 0
            )
            latencies: list[float] = []
            recent_signals = db.execute(
                select(LiveClip.signals_json)
                .where(LiveClip.session_id == runtime.session_id)
                .order_by(LiveClip.created_at.desc())
                .limit(20)
            ).scalars().all()
            for signals in recent_signals:
                value = ((signals or {}).get("latency_ms") or {}).get("moment_to_ready_ms")
                if isinstance(value, (int, float)):
                    latencies.append(float(value))
            if latencies:
                runtime.last_moment_to_clip_ms = latencies[0]

            stats.update(
                {
                    "clip_count": clip_count,
                    "moment_count": moment_count,
                    "reconnects": runtime.reconnects,
                    "auto_clip": runtime.auto_clip,
                    "clip_queue_depth": runtime.clip_queue.qsize(),
                    "clip_queue_dropped": runtime.dropped_moments,
                    "last_moment_to_clip_ms": runtime.last_moment_to_clip_ms,
                    "avg_moment_to_clip_ms": (
                        round(sum(latencies) / len(latencies), 1) if latencies else None
                    ),
                    "last_transcription_ms": next(
                        (
                            ((signals or {}).get("latency_ms") or {}).get("transcription_ms")
                            for signals in recent_signals
                            if ((signals or {}).get("latency_ms") or {}).get("transcription_ms")
                            is not None
                        ),
                        None,
                    ),
                    "transcript_cache_hits": sum(
                        1
                        for signals in recent_signals
                        if (signals or {}).get("transcript_cache") == "hit"
                    ),
                }
            )
            row.stats_json = stats
            row.duration = round(duration, 2)
            row.last_heartbeat_at = now
            if runtime.status in ACTIVE_STATES and row.status not in FINAL_STATES:
                if row.status != "PAUSED":
                    row.status = runtime.status
            if runtime.info and runtime.info.thumbnail_url:
                row.thumbnail_url = runtime.info.thumbnail_url

    # ------------------------------------------------------------------
    # Chat callbacks and moments
    # ------------------------------------------------------------------

    def _on_chat_status(self, runtime: _Runtime, status: str, error: str | None) -> None:
        self._persist_session(
            runtime.session_id,
            chat_status=status,
            chat_error=(error or None) if status in {"UNAVAILABLE", "ERROR", "RECONNECTING"} else None,
        )

    def _on_moment(self, runtime: _Runtime, score: PulseScore) -> None:
        review = dict(score.review or {})
        try:
            anchor = float(review.get("anchor") or score.peak_at or score.window_end)
        except (TypeError, ValueError):
            anchor = float(score.window_end)
        if anchor <= 0:
            anchor = float(score.window_end)
        signals = dict(score.signals_json)
        signals["review"] = review
        with session_scope() as db:
            moment = ViralMomentDetection(
                session_id=runtime.session_id,
                at=round(anchor, 3),
                window_start=round(score.window_start, 3),
                window_end=round(score.window_end, 3),
                score=round(score.score, 1),
                potential=score.potential,
                signals_json=signals,
                reason=score.reason,
                keywords_json=score.keyword_hits[:12],
                message_count=score.message_count,
                participant_count=score.participant_count,
                status="DETECTED",
            )
            db.add(moment)
            db.flush()
            moment_id = moment.id
        logger.info(
            "Live moment %s detected: score=%.1f review=%s anchor=%.1f potential=%s signals=%s reason=%s",
            moment_id,
            score.score,
            review.get("summary") or "not_reviewed",
            anchor,
            score.potential or "unknown",
            ",".join(score.triggered_signals) or "none",
            score.reason,
        )
        record_decision_event(
            event_type="live_detected",
            decision="detected",
            source="auto",
            session_id=runtime.session_id,
            moment_id=moment_id,
            reason=review.get("summary") or score.reason,
            after={
                "score": round(score.score, 1),
                "review_score": review.get("review_score"),
                "review_reasons": review.get("reasons") or [],
                "anchor": round(anchor, 3),
                "triggered_signals": score.triggered_signals,
                "media_signals": score.media_signals,
            },
        )
        if runtime.auto_clip and not runtime.stop_event.is_set() and runtime.buffer is not None:
            self._enqueue_moment(runtime, moment_id)

    def _queue_moment_id(self, runtime: _Runtime, moment_id: str) -> bool:
        """Queue a moment, keeping the best moments when the queue is full."""

        try:
            runtime.clip_queue.put_nowait(moment_id)
            return True
        except queue.Full:
            pass

        # Drain with the public Queue API so unfinished-task accounting stays
        # correct, then re-queue the highest-score moments first.
        items = [moment_id]
        while True:
            try:
                items.append(str(runtime.clip_queue.get_nowait()))
            except queue.Empty:
                break
        items = list(dict.fromkeys(item for item in items if item))
        with session_scope() as db:
            rows = db.execute(
                select(ViralMomentDetection).where(ViralMomentDetection.id.in_(items))
            ).scalars().all()
            scores = {row.id: float(row.score or 0.0) for row in rows}

        items.sort(key=lambda item: scores.get(item, 0.0), reverse=True)
        maxsize = runtime.clip_queue.maxsize or len(items)
        kept, dropped = items[:maxsize], items[maxsize:]
        for item in dropped:
            self._set_moment(
                item,
                "SKIPPED",
                error="Skipped: higher-priority moments filled the live clip queue.",
            )
        runtime.dropped_moments += len(dropped)
        for item in kept:
            runtime.clip_queue.put_nowait(item)
        return moment_id in kept

    def _enqueue_moment(self, runtime: _Runtime, moment_id: str) -> None:
        """Mark a moment pending and hand it to the serial clip worker."""
        self._set_moment(moment_id, "PENDING")
        self._queue_moment_id(runtime, moment_id)
        self._refresh_pending_protect(runtime)

    def _refresh_pending_protect(self, runtime: _Runtime) -> None:
        """Keep the pre-event range of every queued moment out of cleanup."""
        try:
            pre = float(runtime.config.get("pre_event_sec", 0.0))
            with session_scope() as db:
                rows = db.execute(
                    select(ViralMomentDetection.at).where(
                        ViralMomentDetection.session_id == runtime.session_id,
                        ViralMomentDetection.status.in_(("PENDING", "PROCESSING")),
                    )
                ).scalars().all()
            runtime.pending_protect = min(
                (max(0.0, float(at) - pre) for at in rows), default=None
            )
        except Exception:
            logger.debug("Could not refresh pending moment protection", exc_info=True)

    def _requeue_moments(self, runtime: _Runtime) -> int:
        """Queue durable pending moments for this session after (re)connect."""
        with session_scope() as db:
            rows = db.execute(
                select(ViralMomentDetection)
                .where(
                    ViralMomentDetection.session_id == runtime.session_id,
                    ViralMomentDetection.status.in_(("PENDING", "PROCESSING")),
                )
                .order_by(ViralMomentDetection.at.asc())
            ).scalars().all()
            ids = [row.id for row in rows]
            for row in rows:
                if row.status == "PROCESSING":
                    row.status = "PENDING"
        for moment_id in ids:
            self._queue_moment_id(runtime, moment_id)
        if ids:
            self._refresh_pending_protect(runtime)
            logger.info("Requeued %d pending moment clip(s) for %s", len(ids), runtime.session_id)
        return len(ids)

    def _set_moment(
        self,
        moment_id: str,
        status: str,
        *,
        error: str | None = None,
        live_clip_id: str | None = None,
    ) -> None:
        with session_scope() as db:
            moment = db.get(ViralMomentDetection, moment_id)
            if moment is None:
                return
            moment.status = status
            if live_clip_id:
                moment.live_clip_id = live_clip_id
            if status == "CLIPPED":
                moment.error = None
            elif error:
                moment.error = error[:1000]

    def _fail_pending_moments(self, session_id: str, reason: str) -> None:
        with session_scope() as db:
            rows = db.execute(
                select(ViralMomentDetection).where(
                    ViralMomentDetection.session_id == session_id,
                    ViralMomentDetection.status.in_(("PENDING", "PROCESSING")),
                )
            ).scalars().all()
            for moment in rows:
                moment.status = "FAILED"
                moment.error = reason[:1000]

    def _clip_worker(self, runtime: _Runtime) -> None:
        while True:
            try:
                item = runtime.clip_queue.get(timeout=1.0)
            except queue.Empty:
                if runtime.stop_event.is_set():
                    return
                continue
            if item is None:
                return
            moment_id = str(item)
            try:
                # Leaving the row PENDING on shutdown lets the next runtime
                # (after a reconnect or backend restart) resume it from the DB.
                if runtime.stop_event.is_set():
                    continue
                with session_scope() as db:
                    moment = db.get(ViralMomentDetection, moment_id)
                    if moment is None:
                        continue
                    status = moment.status
                    existing_clip_id = moment.live_clip_id
                    moment_at = float(moment.at)
                if existing_clip_id:
                    self._set_moment(moment_id, "CLIPPED", live_clip_id=existing_clip_id)
                    continue
                if status != "PENDING":
                    continue
                if not runtime.auto_clip:
                    self._set_moment(
                        moment_id,
                        "DETECTED",
                        error="Auto-clipping is off; clip this moment manually.",
                    )
                    continue
                if runtime.buffer is None:
                    self._set_moment(moment_id, "FAILED", error="Live capture is not running.")
                    continue

                try:
                    clip_id = self._generate_for_moment(
                        runtime,
                        moment_id,
                        mode="auto",
                        allow_partial=False,
                        mark_processing=True,
                    )
                    self._set_moment(moment_id, "CLIPPED", live_clip_id=clip_id)
                    runtime.last_auto_at = moment_at
                    record_decision_event(
                        event_type="live_clip_created",
                        decision="keep",
                        source="auto",
                        session_id=runtime.session_id,
                        moment_id=moment_id,
                        live_clip_id=clip_id,
                        after={"mode": "auto", "at": round(moment_at, 3)},
                    )
                    logger.info("Auto clip %s created from moment %s", clip_id, moment_id)
                except (OverlappingClipError, DuplicateClipError) as exc:
                    self._set_moment(moment_id, "DUPLICATE", error=exc.message)
                except IncompleteBufferError as exc:
                    if runtime.stop_event.is_set():
                        # Shutdown or an explicit stop interrupted the wait;
                        # leave the durable row pending so the next runtime
                        # resumes it.
                        self._set_moment(moment_id, "PENDING")
                        continue
                    # A genuine wait timeout is a failure with an actionable
                    # reason, not a silent skip. The moment stays visible.
                    self._set_moment(moment_id, "FAILED", error=str(exc))
                    logger.warning("Auto clip timed out for moment %s: %s", moment_id, exc)
                except AppError as exc:
                    if exc.code == "LIVE_NOT_CAPTURING":
                        self._set_moment(moment_id, "PENDING", error=exc.message)
                    else:
                        self._set_moment(moment_id, "FAILED", error=exc.message)
                    logger.warning("Auto clip failed for moment %s: %s", moment_id, exc.message)
                except Exception as exc:  # pragma: no cover - defensive
                    self._set_moment(moment_id, "FAILED", error=str(exc)[:500])
                    logger.exception("Auto clip crashed for moment %s", moment_id)
            finally:
                # Recompute after every item so queued moments keep their
                # pre-event footage and finished ones release it.
                self._refresh_pending_protect(runtime)

    def _moment_window(
        self,
        runtime: _Runtime,
        moment_at: float,
        pre_event_sec: float | None,
        post_event_sec: float | None,
        *,
        signals: dict[str, Any] | None = None,
        mode: str = "auto",
    ) -> tuple[float, float, float, float]:
        pre = float(
            pre_event_sec if pre_event_sec is not None else runtime.config["pre_event_sec"]
        )
        post = float(
            post_event_sec if post_event_sec is not None else runtime.config["post_event_sec"]
        )
        pre, post = self._adjust_window_for_signals(runtime, pre, post, signals, mode)
        start = max(0.0, float(moment_at) - pre)
        end = float(moment_at) + post
        start, end = self._snap_window_to_segments(runtime, start, end)
        return start, end, pre, post

    @staticmethod
    def _adjust_window_for_signals(
        runtime: _Runtime,
        pre: float,
        post: float,
        signals: dict[str, Any] | None,
        mode: str,
    ) -> tuple[float, float]:
        """Expand context for gradual builds and strong reactions."""

        if mode != "auto" or not signals:
            return pre, post
        media = signals.get("media_signals") or {}
        if not isinstance(media, dict):
            return pre, post
        gradual_build = max(
            float(media.get("context_shift") or 0.0),
            float(media.get("voice_activity") or 0.0),
        )
        reaction = max(
            float(media.get("audio_energy") or 0.0),
            float(media.get("audio_peak") or 0.0),
            float(media.get("visual_activity") or 0.0),
            float(media.get("scene_change") or 0.0),
        )
        if gradual_build >= 0.55:
            pre *= 1.3
        if reaction >= 0.7:
            post *= 1.45
        elif gradual_build >= 0.5:
            post *= 1.2
        max_total = max(20.0, float(runtime.config.get("buffer_seconds", 120.0)) * 0.9)
        total = pre + post
        if total > max_total:
            scale = max_total / total
            pre, post = pre * scale, post * scale
        return pre, post

    @staticmethod
    def _snap_window_to_segments(
        runtime: _Runtime, start: float, end: float
    ) -> tuple[float, float]:
        """Align cuts to segment boundaries so reactions are not cut mid-beat."""

        buffer = runtime.buffer
        if buffer is None:
            return start, end
        try:
            segments = buffer.segments(complete_only=True)
        except Exception:
            return start, end
        if not segments:
            return start, end
        earlier = [segment.start for segment in segments if segment.start <= start + 0.25]
        if earlier:
            start = max(earlier)
        later = [segment.end for segment in segments if segment.end >= end - 0.25]
        if later:
            end = min(later)
        if end - start < 2.0:
            return start, max(end, start + 2.0)
        return start, end

    def _wait_for_event_footage(self, runtime: _Runtime, end: float, *, post: float) -> None:
        buffer = runtime.buffer
        if buffer is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Reconnect the stream, then clip this moment.",
                code="LIVE_NOT_CAPTURING",
            )
        latest = buffer.latest_complete_end()
        earliest = buffer.earliest_start()
        if latest is not None and latest >= end - 0.5:
            return
        # Do not wait for footage that has already rotated out of the buffer.
        if earliest is not None and end <= earliest:
            raise IncompleteBufferError(
                f"This moment's footage (through {end:.1f}s) has left the rolling buffer "
                f"(available {earliest:.1f}-{latest:.1f}s).",
                earliest=earliest,
                latest=latest,
                hint="Clip a newer moment, or reconnect to restart capture.",
            )
        logger.info(
            "Waiting for post-event footage for %s: need %.1fs, buffer %.1f-%.1fs",
            runtime.session_id,
            end,
            earliest if earliest is not None else -1,
            latest if latest is not None else -1,
        )
        timeout = post + max(30.0, float(settings.live_segment_stall_sec) + 10.0)
        if buffer.wait_for(end, timeout=timeout):
            return
        available = buffer.latest_complete_end()
        have = f"{available:.0f}s" if available is not None else "no usable footage"
        raise IncompleteBufferError(
            f"The post-event footage did not arrive within {timeout:.0f}s "
            f"(needed stream time {end:.0f}s, last usable segment at {have}). "
            "The capture may be stalled or the stream ended.",
            earliest=buffer.earliest_start(),
            latest=available,
        )

    def _generate_for_moment(
        self,
        runtime: _Runtime,
        moment_id: str,
        *,
        mode: str,
        allow_partial: bool,
        pre_event_sec: float | None = None,
        post_event_sec: float | None = None,
        mark_processing: bool = False,
    ) -> str:
        """Wait for footage, then assemble one clip for a detected moment.

        Waiting happens before the per-runtime clip lock so a slow moment does
        not block a manual capture. The lock (and a second DB read) makes sure
        only one worker ever creates a file for the moment.
        """
        with session_scope() as db:
            moment = db.get(ViralMomentDetection, moment_id)
            if moment is None:
                raise NotFoundError("Detected moment not found.", code="LIVE_MOMENT_NOT_FOUND")
            moment_at = float(moment.at)
            score = float(moment.score)
            potential = getattr(moment, "potential", None)
            reason = moment.reason
            signals = dict(moment.signals_json or {})
            existing_clip_id = moment.live_clip_id
        if existing_clip_id:
            with session_scope() as db:
                existing = db.get(LiveClip, existing_clip_id)
                if existing is not None and existing.file_path and Path(existing.file_path).exists():
                    return existing.id

        start, end, _pre, post = self._moment_window(
            runtime, moment_at, pre_event_sec, post_event_sec, signals=signals, mode=mode
        )
        logger.info(
            "Clipping moment %s at stream time %.1fs (mode=%s): window %.1f-%.1fs, "
            "pre=%.1fs post=%.1fs",
            moment_id,
            moment_at,
            mode,
            start,
            end,
            _pre,
            post,
        )
        # A manual clip may already be protecting an earlier range while this
        # moment waits for post-event footage. Protect the earliest needed
        # offset and restore the previous value so neither operation drops the
        # other's footage during cleanup.
        previous_protect = runtime.protect_from
        runtime.protect_from = (
            start if previous_protect is None else min(float(previous_protect), start)
        )
        try:
            if allow_partial:
                # A manual click must use the footage that is already usable.
                # A short grace covers a segment finalizing right now, but never
                # blocks the request waiting for post-roll that may never arrive.
                if runtime.buffer is not None:
                    runtime.buffer.wait_for(end, timeout=3.0)
            else:
                # Background auto-clipping stays durable: keep the moment
                # pending until real post-event footage exists.
                self._wait_for_event_footage(runtime, end, post=post)
            if mark_processing:
                with session_scope() as db:
                    moment = db.get(ViralMomentDetection, moment_id)
                    if moment is not None and moment.status == "PENDING":
                        moment.status = "PROCESSING"
            with runtime.clip_lock:
                # Another worker may have completed this moment while we waited.
                with session_scope() as db:
                    moment = db.get(ViralMomentDetection, moment_id)
                    if moment is not None and moment.live_clip_id:
                        existing = db.get(LiveClip, moment.live_clip_id)
                        if (
                            existing is not None
                            and existing.file_path
                            and Path(existing.file_path).exists()
                        ):
                            return existing.id
                generator = self._generator(runtime.session_id)
                return generator.generate(
                    start,
                    end,
                    mode=mode,
                    viral_score=score,
                    potential=potential,
                    reason=reason,
                    signals=signals,
                    moment_id=moment_id,
                    # Footage was already awaited above; a short grace covers a
                    # segment that finalized between the check and the lock.
                    wait_timeout=5.0,
                    allow_partial=allow_partial,
                )
        finally:
            runtime.protect_from = previous_protect

    # ------------------------------------------------------------------
    # Session actions
    # ------------------------------------------------------------------

    def _require_session(self, db, session_id: str) -> LiveStreamSession:
        row = db.get(LiveStreamSession, session_id)
        if row is None:
            raise NotFoundError("Live session not found.", code="LIVE_SESSION_NOT_FOUND")
        return row

    def get_session(self, db, session_id: str) -> LiveSessionOut:
        return self.session_out(self._require_session(db, session_id))

    def list_sessions(self, db, *, limit: int = 50) -> list[LiveSessionOut]:
        rows = db.execute(
            select(LiveStreamSession)
            .where(LiveStreamSession.user_id == "local")
            .order_by(LiveStreamSession.created_at.desc())
            .limit(limit)
        ).scalars().all()
        return [self.session_out(row) for row in rows]

    def update_session(self, db, session_id: str, payload) -> LiveSessionOut:
        row = self._require_session(db, session_id)
        if payload.title:
            row.title = payload.title[:300]
        if payload.config is not None:
            config = {**default_config(), **(row.config_json or {})}
            config.update(payload.config.model_dump(exclude_unset=True))
            config = _normalize_live_config(config)
            if config["pre_event_sec"] + config["post_event_sec"] > config["buffer_seconds"]:
                raise ValidationError(
                    "The pre/post-event window must fit inside the rolling buffer.",
                    code="LIVE_BUFFER_WINDOW",
                )
            row.config_json = config
            runtime = self._runtime(session_id)
            if runtime is not None:
                runtime.config = dict(config)
                runtime.auto_clip = bool(config.get("auto_clip", True)) and row.status != "PAUSED"
                if runtime.chat is not None:
                    runtime.chat.detector.configure(
                        sensitivity=float(config["sensitivity"]),
                        min_score=float(config["min_viral_score"]),
                        cooldown_sec=float(config["cooldown_sec"]),
                        merge_sec=float(config["merge_sec"]),
                        sensitivity_level=config.get("sensitivity_level"),
                    )
                if runtime.buffer is not None:
                    runtime.buffer.buffer_seconds = float(config["buffer_seconds"])
        db.commit()
        db.refresh(row)
        return self.session_out(row)

    def pause_session(self, db, session_id: str) -> LiveSessionOut:
        row = self._require_session(db, session_id)
        if row.status not in ("CONNECTED", "RECONNECTING"):
            raise ConflictError(
                "Only a connected session can be paused.",
                code="LIVE_NOT_CONNECTED",
            )
        row.status = "PAUSED"
        runtime = self._runtime(session_id)
        if runtime is not None:
            runtime.auto_clip = False
        db.commit()
        db.refresh(row)
        return self.session_out(row)

    def resume_session(self, db, session_id: str) -> LiveSessionOut:
        row = self._require_session(db, session_id)
        if row.status != "PAUSED":
            raise ConflictError(
                "This session is not paused.",
                code="LIVE_NOT_PAUSED",
            )
        runtime = self._runtime(session_id)
        if runtime is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Reconnect the stream to resume.",
                code="LIVE_NOT_CAPTURING",
            )
        row.status = "CONNECTED"
        runtime.auto_clip = bool(runtime.config.get("auto_clip", True))
        db.commit()
        db.refresh(row)
        return self.session_out(row)

    def stop_session(self, db, session_id: str, *, status: str = "STOPPED") -> LiveSessionOut:
        row = self._require_session(db, session_id)
        runtime = self._runtime(session_id)
        if runtime is not None:
            runtime.stop_event.set()
            runtime.clip_queue.put(None)
            if runtime.chat is not None:
                runtime.chat.stop()
            if runtime.buffer is not None:
                # Stop FFmpeg before waiting for the clip worker so an
                # in-flight wait_for() cannot block the request for its full
                # post-event timeout.
                try:
                    runtime.buffer.stop()
                except Exception:
                    logger.debug("Buffer stop failed", exc_info=True)
            if runtime.clip_thread is not None:
                runtime.clip_thread.join(timeout=30)
            if runtime.buffer is not None:
                try:
                    runtime.buffer.discard()
                except Exception:
                    logger.debug("Buffer discard failed", exc_info=True)
            if runtime.thread is not None and runtime.thread is not threading.current_thread():
                runtime.thread.join(timeout=10)
            self._drop_runtime(session_id)
        # The clip worker has stopped, so nothing will pick these up. Fail them
        # with an explicit reason instead of leaving Pending/Processing forever.
        pending = db.execute(
            select(ViralMomentDetection).where(
                ViralMomentDetection.session_id == session_id,
                ViralMomentDetection.status.in_(("PENDING", "PROCESSING")),
            )
        ).scalars().all()
        for moment in pending:
            moment.status = "FAILED"
            moment.error = (
                "Capture stopped before this moment could be clipped. "
                "Reconnect and clip it manually while the footage is still buffered."
            )
        row.status = status
        row.ended_at = utcnow()
        row.last_heartbeat_at = utcnow()
        row.chat_status = "STOPPED"
        row.stats_json = {
            **(row.stats_json or {}),
            "capture_active": False,
            "messages_per_sec": 0.0,
        }
        db.commit()
        db.refresh(row)
        logger.info("Live session %s -> %s", session_id, status)
        return self.session_out(row)

    def reconnect_session(self, db, session_id: str) -> LiveSessionOut:
        row = self._require_session(db, session_id)
        if row.status in ("CONNECTED", "PAUSED", "RECONNECTING"):
            runtime = self._runtime(session_id)
            if runtime is not None and runtime.buffer is not None:
                if row.status == "PAUSED":
                    return self.session_out(row)
                runtime.buffer.restart()
                return self.session_out(row)
        if row.status not in FINAL_STATES:
            raise ConflictError(
                "This session is still connecting.",
                code="LIVE_ALREADY_CONNECTING",
            )
        row.status = "RECONNECTING"
        row.ended_at = None
        row.error = None
        row.error_code = None
        row.hint = None
        row.chat_status = "PENDING"
        row.chat_error = None
        db.commit()
        db.refresh(row)
        self._start_runtime(session_id)
        return self.session_out(row)

    # ------------------------------------------------------------------
    # Manual and moment clips
    # ------------------------------------------------------------------

    def _generator(self, session_id: str) -> LiveClipGenerator:
        runtime = self._runtime(session_id)
        if runtime is None or runtime.buffer is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Reconnect the stream, then capture a clip while it is live.",
                code="LIVE_NOT_CAPTURING",
            )
        return LiveClipGenerator(
            session_id,
            runtime.buffer,
            platform=runtime.platform,
            stream_title=(runtime.info.title if runtime.info else runtime.platform),
            source_url=runtime.url,
        )

    def manual_clip(self, db, session_id: str, payload) -> LiveClipOut:
        self._require_session(db, session_id)
        runtime = self._runtime(session_id)
        if runtime is None or runtime.buffer is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Manual clips can only be captured while the stream is connected.",
                code="LIVE_NOT_CAPTURING",
            )
        buffer = runtime.buffer
        latest = buffer.latest_complete_end()
        earliest = buffer.earliest_start()
        if latest is None or earliest is None:
            raise ConflictError(
                "The rolling buffer has no complete segments yet.",
                hint="Wait a few seconds for capture to produce footage.",
                code="LIVE_BUFFER_EMPTY",
            )
        available = max(0.0, latest - earliest)
        if available < 2.0:
            raise ConflictError(
                f"Only {available:.1f}s of usable footage is buffered.",
                hint="Wait for the next complete segment.",
                code="LIVE_BUFFER_TOO_SHORT",
            )
        end = float(payload.end_offset) if payload.end_offset is not None else latest
        end = min(max(end, earliest + min(2.0, available)), latest)
        requested = float(
            payload.duration_sec
            if payload.duration_sec is not None
            else min(settings.live_manual_default_sec, available)
        )
        if requested < 2.0:
            raise ValidationError("A live clip must be at least 2 seconds long.", code="LIVE_CLIP_TOO_SHORT")
        # Use whatever is genuinely buffered: a 60s request with 45s available
        # becomes a 45s clip instead of a rejected request. The cap only applies
        # to the configured maximum, never to the current buffer length.
        duration = min(requested, settings.live_manual_max_sec, available)
        duration = max(2.0, duration)
        start = max(earliest, end - duration)
        end = min(latest, start + duration)
        if end - start < 2.0:
            raise ConflictError(
                f"Only {available:.1f}s of usable footage is buffered.",
                hint="Wait for more footage before requesting this clip.",
                code="LIVE_BUFFER_TOO_SHORT",
            )
        generator = self._generator(session_id)
        with runtime.clip_lock:
            # Never clobber a pending moment's protection while this manual
            # clip runs; merge to the earliest offset and restore afterwards.
            previous_protect = runtime.protect_from
            runtime.protect_from = (
                start if previous_protect is None else min(float(previous_protect), start)
            )
            try:
                clip_id = generator.generate(
                    start,
                    end,
                    mode="manual",
                    reason="Manual capture from the live dashboard.",
                    signals={"requested_duration": round(requested, 3)},
                    wait_timeout=2.0,
                    allow_partial=True,
                )
            finally:
                runtime.protect_from = previous_protect
        return self.clip_out(db, db.get(LiveClip, clip_id))

    def clip_moment(self, db, session_id: str, moment_id: str, payload) -> LiveClipOut:
        self._require_session(db, session_id)
        moment = db.get(ViralMomentDetection, moment_id)
        if moment is None or moment.session_id != session_id:
            raise NotFoundError("Detected moment not found.", code="LIVE_MOMENT_NOT_FOUND")
        if moment.live_clip_id:
            existing = db.get(LiveClip, moment.live_clip_id)
            if existing is not None:
                return self.clip_out(db, existing)
        runtime = self._runtime(session_id)
        if runtime is None or runtime.buffer is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Detected moments can only be clipped while the stream is connected.",
                code="LIVE_NOT_CAPTURING",
            )
        if moment.status == "PROCESSING":
            raise ConflictError(
                "This moment is already being clipped.",
                hint="Wait for the current capture to finish.",
                code="LIVE_MOMENT_BUSY",
            )
        self._set_moment(moment_id, "PROCESSING")
        try:
            clip_id = self._generate_for_moment(
                runtime,
                moment_id,
                mode="manual",
                # A manual click should still use whatever pre-event footage is
                # buffered instead of rejecting a moment near the buffer start.
                allow_partial=True,
                pre_event_sec=payload.pre_event_sec,
                post_event_sec=payload.post_event_sec,
            )
        except (OverlappingClipError, DuplicateClipError) as exc:
            self._set_moment(moment_id, "DUPLICATE", error=exc.message)
            raise
        except IncompleteBufferError as exc:
            # Capture still starting is temporary: leave the moment retryable
            # instead of burning it as a permanent failure.
            self._set_moment(
                moment_id,
                "DETECTED" if exc.initializing else "FAILED",
                error=str(exc),
            )
            raise
        except AppError as exc:
            self._set_moment(moment_id, "FAILED", error=exc.message)
            raise
        self._set_moment(moment_id, "CLIPPED", live_clip_id=clip_id)
        return self.clip_out(db, db.get(LiveClip, clip_id))

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------

    def dashboard(self, db, session_id: str) -> LiveDashboardOut:
        row = self._require_session(db, session_id)
        session = self.session_out(row)
        runtime = self._runtime(session_id)
        chat_series: list[LiveChatPoint] = []
        if runtime is not None and runtime.chat is not None:
            chat_series = [LiveChatPoint(**point) for point in runtime.chat.series()]
        if not chat_series:
            events = db.execute(
                select(ChatActivityEvent.at)
                .where(ChatActivityEvent.session_id == session_id)
                .order_by(ChatActivityEvent.at.desc())
                .limit(1500)
            ).scalars().all()
            buckets: dict[float, int] = {}
            for at in events:
                bucket = int(float(at) // 2) * 2.0
                buckets[bucket] = buckets.get(bucket, 0) + 1
            chat_series = [
                LiveChatPoint(at=at, messages=count, score=0.0)
                for at, count in sorted(buckets.items())[-90:]
            ]
        recent = db.execute(
            select(ChatActivityEvent)
            .where(ChatActivityEvent.session_id == session_id)
            .order_by(ChatActivityEvent.at.desc())
            .limit(40)
        ).scalars().all()
        moments = db.execute(
            select(ViralMomentDetection)
            .where(ViralMomentDetection.session_id == session_id)
            .order_by(ViralMomentDetection.at.desc())
            .limit(25)
        ).scalars().all()
        clips = db.execute(
            select(LiveClip)
            .where(LiveClip.session_id == session_id)
            .order_by(LiveClip.created_at.desc())
            .limit(50)
        ).scalars().all()
        return LiveDashboardOut(
            session=session,
            chat_series=chat_series,
            recent_events=[LiveEventOut.model_validate(event) for event in reversed(recent)],
            moments=[LiveMomentOut.model_validate(moment) for moment in moments],
            clips=[self.clip_out(db, clip) for clip in clips],
        )

    def list_events(self, db, session_id: str, *, limit: int = 100) -> list[LiveEventOut]:
        self._require_session(db, session_id)
        rows = db.execute(
            select(ChatActivityEvent)
            .where(ChatActivityEvent.session_id == session_id)
            .order_by(ChatActivityEvent.at.desc())
            .limit(limit)
        ).scalars().all()
        return [LiveEventOut.model_validate(row) for row in reversed(rows)]

    def list_moments(self, db, session_id: str, *, limit: int = 100) -> list[LiveMomentOut]:
        self._require_session(db, session_id)
        rows = db.execute(
            select(ViralMomentDetection)
            .where(ViralMomentDetection.session_id == session_id)
            .order_by(ViralMomentDetection.at.desc())
            .limit(limit)
        ).scalars().all()
        return [LiveMomentOut.model_validate(row) for row in rows]

    # ------------------------------------------------------------------
    # Clip library
    # ------------------------------------------------------------------

    def list_clips(
        self,
        db,
        *,
        platform: str | None = None,
        session_id: str | None = None,
        search: str | None = None,
        min_score: float | None = None,
        sort: str = "recent",
        limit: int = 60,
        offset: int = 0,
    ) -> tuple[list[LiveClipOut], int]:
        query = select(LiveClip)
        count_query = select(func.count(LiveClip.id))
        filters = []
        if platform and platform != "all":
            filters.append(LiveClip.platform == platform)
        if session_id:
            filters.append(LiveClip.session_id == session_id)
        if search:
            pattern = f"%{search.strip()}%"
            filters.append(
                LiveClip.title.ilike(pattern)
                | LiveClip.stream_title.ilike(pattern)
                | LiveClip.reason.ilike(pattern)
            )
        if min_score is not None:
            filters.append(LiveClip.viral_score >= min_score)
        if filters:
            query = query.where(*filters)
            count_query = count_query.where(*filters)
        if sort == "score":
            query = query.order_by(LiveClip.viral_score.desc(), LiveClip.created_at.desc())
        elif sort == "oldest":
            query = query.order_by(LiveClip.created_at.asc())
        else:
            query = query.order_by(LiveClip.created_at.desc())
        total = int(db.scalar(count_query) or 0)
        rows = db.execute(query.limit(limit).offset(offset)).scalars().all()
        return [self.clip_out(db, row) for row in rows], total

    def get_clip(self, db, live_clip_id: str) -> LiveClipOut:
        row = db.get(LiveClip, live_clip_id)
        if row is None:
            raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")
        return self.clip_out(db, row)

    def rename_clip(self, db, live_clip_id: str, title: str) -> LiveClipOut:
        row = db.get(LiveClip, live_clip_id)
        if row is None:
            raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")
        row.title = title[:300]
        clip = db.get(Clip, row.clip_id)
        if clip is not None:
            clip.title = title[:300]
        db.commit()
        db.refresh(row)
        return self.clip_out(db, row)

    def delete_clip(self, live_clip_id: str) -> None:
        from app.services.live.clip_generator import LiveClipGenerator

        if not LiveClipGenerator.delete_clip(live_clip_id):
            raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")

    def retry_clip(self, db, live_clip_id: str) -> LiveClipOut:
        row = db.get(LiveClip, live_clip_id)
        if row is None:
            raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")
        if row.processing_status == "COMPLETED":
            raise ConflictError(
                "This live clip is already prepared.",
                hint="Open the editor to change captions or re-render it.",
                code="LIVE_CLIP_ALREADY_PREPARED",
            )
        project = db.get(Project, row.project_id)
        if project is None:
            raise NotFoundError("The live clip project is missing.", code="LIVE_CLIP_PROJECT_MISSING")
        busy = db.execute(
            select(Job).where(Job.project_id == project.id, Job.status.in_(
                ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")
            )).limit(1)
        ).scalar_one_or_none()
        if busy is not None:
            raise ConflictError(
                "A preparation job is already queued for this clip.",
                code="LIVE_CLIP_BUSY",
            )
        row.status = "PROCESSING"
        row.processing_status = "QUEUED"
        row.processing_error = None
        db.add(
            Job(
                project_id=project.id,
                kind="live_clip",
                status="QUEUED",
                stage="QUEUED",
                progress=0.0,
                message="Re-queued live clip preparation",
                payload_json={"live_clip_id": row.id},
            )
        )
        db.commit()
        db.refresh(row)
        from app.workers.runtime import get_queue

        get_queue().notify()
        return self.clip_out(db, row)

    def clip_out(self, db, row: LiveClip | None) -> LiveClipOut:
        if row is None:
            raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")
        clip = db.get(Clip, row.clip_id)
        source = Path(row.file_path) if row.file_path else None
        thumb = Path(row.thumbnail_path) if row.thumbnail_path else None
        has_source = bool(source and source.exists())
        rendered = bool(clip and clip.output_path and Path(clip.output_path).exists())
        result = LiveClipOut(
            id=row.id,
            session_id=row.session_id,
            project_id=row.project_id,
            clip_id=row.clip_id,
            title=row.title,
            platform=row.platform,
            stream_title=row.stream_title,
            source_url=row.source_url,
            mode=row.mode,
            start_offset=row.start_offset,
            end_offset=row.end_offset,
            duration=row.duration,
            viral_score=row.viral_score,
            potential=row.potential,
            reason=row.reason,
            signals_json=dict(row.signals_json or {}),
            status=row.status,
            processing_status=row.processing_status,
            processing_error=row.processing_error,
            thumbnail_url=live_clip_thumbnail_url(row) if thumb and thumb.exists() else None,
            video_url=live_clip_video_url(row) if has_source else None,
            download_url=f"/api/live/clips/{row.id}/download",
            rendered_video_url=clip_video_url(clip) if rendered and clip is not None else None,
            clip_status=clip.status if clip else None,
            render_status=clip.status if clip else None,
            render_error=clip.render_error if clip else None,
            size_bytes=row.size_bytes,
            width=row.width,
            height=row.height,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        # Auto-edit state is derived from the shared durable tables.
        from app.services.auto_edit import clip_edit_status

        for key, value in clip_edit_status(db, row.clip_id).items():
            setattr(result, key, value)
        return result

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def session_out(self, row: LiveStreamSession) -> LiveSessionOut:
        stats = dict(row.stats_json or {})
        runtime = self._runtime(row.id)
        active = bool(runtime is not None and row.status in ACTIVE_STATES)
        preview_kind = "none"
        if row.preview_url:
            preview_kind = "video" if row.platform == "hls" else "iframe"
        return LiveSessionOut(
            id=row.id,
            user_id=row.user_id,
            url=row.url,
            platform=row.platform,
            title=row.title,
            stream_title=row.stream_title,
            thumbnail_url=row.thumbnail_url,
            preview_url=row.preview_url,
            status=row.status,
            chat_status=row.chat_status,
            chat_error=row.chat_error,
            error=row.error,
            error_code=row.error_code,
            hint=row.hint,
            config_json=dict(row.config_json or {}),
            stats_json=stats,
            duration=row.duration,
            started_at=row.started_at,
            ended_at=row.ended_at,
            last_heartbeat_at=row.last_heartbeat_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            active=active,
            preview_kind=preview_kind,
            chat_available=bool(stats.get("chat_available")),
            chat_note=stats.get("chat_note") or row.chat_error,
        )

    # ------------------------------------------------------------------
    # Platform information
    # ------------------------------------------------------------------

    def platforms(self, db) -> LivePlatformsOut:
        ffmpeg = settings.ffmpeg_available()
        ffprobe = settings.ffprobe_available()
        youtube_connected = False
        try:
            from app.services.publishing import accounts

            account = accounts.get_account(db, "youtube")
            youtube_connected = bool(account is not None and account.access_token_enc)
        except Exception:
            youtube_connected = False
        notes = [
            "Only public streams and manifests you are authorized to process are supported.",
            "DRM-protected, private and members-only streams are never bypassed.",
            "YouTube chat uses the official Data API and the connected YouTube account; "
            "each poll is quota-billed, so long streams may exhaust the daily quota.",
            "Twitch chat uses the public read-only IRC endpoint with an anonymous login.",
            "Direct HLS streams have no chat; use manual clipping from the dashboard.",
        ]
        items = [
            LivePlatformInfo(
                id="youtube",
                label="YouTube Live",
                available=ffmpeg and ffprobe,
                chat_available=youtube_connected,
                requires_credentials=True,
                note=(
                    "Chat needs a connected YouTube account with youtube.readonly. "
                    "Video capture works without it."
                    if not youtube_connected
                    else "YouTube account connected; live chat can be monitored within API quota."
                ),
            ),
            LivePlatformInfo(
                id="twitch",
                label="Twitch",
                available=ffmpeg and ffprobe,
                chat_available=True,
                requires_credentials=False,
                note="Public chat is read anonymously over IRC. Video capture uses the public HLS stream.",
            ),
            LivePlatformInfo(
                id="hls",
                label="Direct HLS (.m3u8)",
                available=ffmpeg and ffprobe,
                chat_available=False,
                requires_credentials=False,
                note="A public HLS manifest can be captured without chat. Manual clipping is available.",
            ),
        ]
        return LivePlatformsOut(
            items=items,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            youtube_connected=youtube_connected,
            twitch_chat=True,
            hls_supported=ffmpeg and ffprobe,
            max_sessions=settings.live_max_sessions,
            notes=notes,
        )


manager = LiveStreamManager()
