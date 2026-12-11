"""Live chat ingestion, persistence and pulse evaluation.

One monitor owns one chat source. Messages arrive on the source thread, are
buffered, persisted in small batches, and scored on a fixed cadence. Detected
moments are handed to the manager, which decides whether to auto-clip them.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import select

from app.config import settings
from app.core.logging import get_logger
from app.db.models import ChatActivityEvent
from app.db.session import session_scope
from app.services.live.base import ChatMessage, ChatSource
from app.services.live.chat_pulse import ChatPulseDetector, PulseScore
from app.services.detection_config import SensitivityLevel
from app.services.moment_intelligence import review_live_pulse

logger = get_logger("services.live.chat")


class LiveChatMonitor:
    def __init__(
        self,
        session_id: str,
        *,
        epoch: datetime,
        stop_event: threading.Event,
        on_moment: Callable[[PulseScore], None],
        on_status: Callable[[str, str | None], None] | None = None,
        auto_clip_enabled: Callable[[], bool] | None = None,
        sensitivity_level: SensitivityLevel | str | None = None,
        signal_sampler: Any | None = None,
    ) -> None:
        self.session_id = session_id
        self.epoch = epoch
        self.epoch_ts = epoch.timestamp()
        self._stop = stop_event
        self._on_moment = on_moment
        self._on_status = on_status
        self._auto_enabled = auto_clip_enabled
        self.detector = ChatPulseDetector(
            window_sec=settings.live_chat_window_sec,
            sensitivity=settings.live_sensitivity,
            min_score=settings.live_min_viral_score,
            cooldown_sec=settings.live_spike_cooldown_sec,
            merge_sec=settings.live_spike_merge_sec,
            sensitivity_level=sensitivity_level or settings.live_sensitivity_level,
        )
        self.signal_sampler = signal_sampler
        self._signal_stop = threading.Event()
        self._signal_lock = threading.Lock()
        self._latest_signals: dict[str, float] = {}
        self._signal_sample_ms = 0.0
        self._signal_thread: threading.Thread | None = None
        self._source: ChatSource | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._pending: list[ChatMessage] = []
        self._series: deque[tuple[float, int, float]] = deque(maxlen=600)
        self._bucket_start = 0.0
        self._bucket_count = 0
        self._last_bucket_score = 0.0
        self._last_persist = 0.0
        self._last_prune = 0.0
        self._status = "PENDING"
        self._error: str | None = None
        self._last_message_at = time.monotonic()
        self.total_messages = 0
        self._authors: deque[str] = deque(maxlen=4000)
        self.current_score = 0.0
        self.peak_score = 0.0
        self.spikes = 0
        self.latest: PulseScore | None = None

    # -- lifecycle -----------------------------------------------------

    def start(self, source: ChatSource | None) -> None:
        self._source = source
        if source is not None:
            source.start(self._on_message, self._handle_status)
        if self.signal_sampler is not None and (
            self._signal_thread is None or not self._signal_thread.is_alive()
        ):
            self._signal_stop.clear()
            self._signal_thread = threading.Thread(
                target=self._sample_loop,
                name=f"live-signal-sampler-{self.session_id}",
                daemon=True,
            )
            self._signal_thread.start()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._loop, name=f"live-chat-monitor-{self.session_id}", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._signal_stop.set()
        if self._signal_thread is not None:
            self._signal_thread.join(timeout=5)
        if self._source is not None:
            try:
                self._source.stop()
            except Exception:
                logger.debug("Chat source stop failed", exc_info=True)
        if self._thread is not None:
            self._thread.join(timeout=4)
        self._persist_pending()
        self._set_status("STOPPED")

    def seed(self, messages: list[ChatMessage]) -> None:
        self.detector.seed(messages)
        self.total_messages += len(messages)
        for message in messages:
            self._authors.append(message.author)

    # -- callbacks -----------------------------------------------------

    def _handle_status(self, status: str, error: str | None) -> None:
        self._set_status(status, error)

    def set_status(self, status: str, error: str | None = None) -> None:
        """Set the initial status for chat-less (media-only) sessions."""

        self._set_status(status, error)

    def _set_status(self, status: str, error: str | None = None) -> None:
        self._status = status
        self._error = error
        if self._on_status is not None:
            try:
                self._on_status(status, error)
            except Exception:  # pragma: no cover
                logger.debug("Chat status hook failed", exc_info=True)

    def _on_message(self, message: ChatMessage) -> None:
        self._last_message_at = time.monotonic()
        with self._lock:
            self.detector.add(message)
            self._pending.append(message)
            self.total_messages += 1
            if message.author:
                self._authors.append(message.author)
            bucket = int(message.at // 2) * 2.0
            if bucket != self._bucket_start:
                if self._bucket_count:
                    self._series.append((self._bucket_start, self._bucket_count, self._last_bucket_score))
                self._bucket_start = bucket
                self._bucket_count = 0
            self._bucket_count += 1
            if len(self._pending) >= 400:
                pending = self._pending
                self._pending = []
            else:
                pending = None
        if pending:
            self._write(pending)

    # -- loops ---------------------------------------------------------

    def _sample_loop(self) -> None:
        """Decode media signals off the scoring path, keeping only the latest."""

        interval = float(settings.live_signal_sample_interval_sec)
        while not self._signal_stop.is_set():
            started = time.perf_counter()
            try:
                signals = self.signal_sampler.collect() if self.signal_sampler else {}
            except Exception:
                logger.debug("Live media signal sampling failed", exc_info=True)
            else:
                with self._signal_lock:
                    self._latest_signals = dict(signals or {})
                self._signal_sample_ms = round((time.perf_counter() - started) * 1000.0, 1)
            self._signal_stop.wait(interval)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._persist_pending()
                now = max(0.0, datetime.now().timestamp() - self.epoch_ts)
                media_signals: dict[str, float] = {}
                if self.signal_sampler is not None:
                    if self._signal_thread is not None and self._signal_thread.is_alive():
                        with self._signal_lock:
                            media_signals = dict(self._latest_signals)
                    else:
                        # Direct `_loop()` users (including tests) have no
                        # sampler thread. Keep the original synchronous path.
                        sample_started = time.perf_counter()
                        try:
                            media_signals = self.signal_sampler.collect()
                        except Exception:
                            logger.debug("Live media signal sampling failed", exc_info=True)
                        self._signal_sample_ms = round(
                            (time.perf_counter() - sample_started) * 1000.0, 1
                        )
                        with self._signal_lock:
                            self._latest_signals = dict(media_signals or {})

                # Remember the strongest recent media sample before scoring so
                # the accepted pulse can anchor its clip window on the peak.
                if media_signals:
                    self.detector.observe_media(now, media_signals)

                evaluation_started = time.perf_counter()
                with self._lock:
                    score = self.detector.evaluate(now, media_signals=media_signals)
                    review = review_live_pulse(
                        {
                            "score": score.score,
                            "threshold": score.threshold,
                            "window_start": score.window_start,
                            "window_end": score.window_end,
                            "signals": score.signals_json,
                        },
                        sensitivity_level=str(getattr(self.detector, "level", "balanced")),
                    )
                    score.review = review
                    score.evaluation_ms = round((time.perf_counter() - evaluation_started) * 1000.0, 1)
                    self.latest = score
                    self.current_score = score.score
                    self.peak_score = max(self.peak_score, score.score)
                    self._last_bucket_score = score.score
                self._maybe_idle_status()
                if score.should_emit and not review.get("accepted", False):
                    logger.info(
                        "Live pulse rejected by second-stage review for %s: reasons=%s score=%.1f "
                        "review_score=%.1f signals=%s",
                        self.session_id,
                        ",".join(review.get("reasons") or []) or "weak_moment",
                        score.score,
                        float(review.get("review_score", score.score)),
                        score.triggered_signals,
                    )
                elif score.should_emit:
                    self.spikes += 1
                    try:
                        self._on_moment(score)
                    except Exception:
                        logger.exception("Live moment handler failed for %s", self.session_id)
                elif score.discard_reason:
                    logger.debug(
                        "Live pulse discarded for %s: reason=%s score=%.1f threshold=%.1f "
                        "signals=%s media=%s",
                        self.session_id,
                        score.discard_reason,
                        score.score,
                        score.threshold,
                        score.triggered_signals,
                        score.media_signals,
                    )
                self._maybe_prune(now)
            except Exception:
                logger.exception("Live chat monitor error for %s", self.session_id)
            self._stop.wait(settings.live_pulse_interval_sec)

    def _maybe_idle_status(self) -> None:
        """Fall back from RECEIVING to CONNECTED when chat goes quiet."""
        if self._status == "RECEIVING" and time.monotonic() - self._last_message_at > 30.0:
            self._set_status("CONNECTED")

    def _maybe_prune(self, now: float) -> None:
        if now - self._last_prune < 60:
            return
        self._last_prune = now
        limit = int(settings.live_chat_history_limit)
        with session_scope() as db:
            ids = [
                row[0]
                for row in db.execute(
                    select(ChatActivityEvent.id)
                    .where(ChatActivityEvent.session_id == self.session_id)
                    .order_by(ChatActivityEvent.at.desc())
                    .offset(limit)
                ).all()
            ]
            if ids:
                db.query(ChatActivityEvent).filter(ChatActivityEvent.id.in_(ids)).delete(
                    synchronize_session=False
                )

    def _persist_pending(self) -> None:
        with self._lock:
            pending = self._pending
            self._pending = []
        if pending:
            self._write(pending)

    def _write(self, pending: list[ChatMessage]) -> None:
        try:
            with session_scope() as db:
                db.add_all(
                    [
                        ChatActivityEvent(
                            session_id=self.session_id,
                            at=round(message.at, 3),
                            author=(message.author or "")[:160],
                            message=(message.text or "")[:4000],
                            kind=message.kind,
                            emojis_json=list(message.emojis or [])[:40],
                        )
                        for message in pending
                    ]
                )
        except Exception:
            logger.exception("Could not persist %d chat message(s)", len(pending))

    # -- stats ---------------------------------------------------------

    def status(self) -> tuple[str, str | None]:
        return self._status, self._error

    @property
    def status_value(self) -> str:
        return self._status

    @property
    def status_error(self) -> str | None:
        return self._error

    def messages_per_second(self) -> float:
        if not self._series:
            return 0.0
        recent = [row for row in list(self._series)[-5:] if row[1]]
        if not recent:
            return 0.0
        return round(sum(row[1] for row in recent) / (len(recent) * 2.0), 2)

    def series(self) -> list[dict[str, float]]:
        with self._lock:
            rows = list(self._series)
            if self._bucket_count:
                rows.append((self._bucket_start, self._bucket_count, self._last_bucket_score))
        return [
            {"at": round(at, 2), "messages": count, "score": round(score, 1)}
            for at, count, score in rows[-90:]
        ]

    def unique_authors(self) -> int:
        return len(set(self._authors))

    def stats(self) -> dict[str, float | int | str | dict[str, Any] | None]:
        stats: dict[str, float | int | str | dict[str, Any] | None] = {
            "total_messages": self.total_messages,
            "messages_per_sec": self.messages_per_second(),
            "unique_participants": self.unique_authors(),
            "current_score": round(self.current_score, 1),
            "peak_score": round(self.peak_score, 1),
            "spike_count": self.spikes,
            "chat_status": self._status,
            "sensitivity_level": getattr(self.detector, "level", "balanced"),
            "last_discard_reason": getattr(self.latest, "discard_reason", None),
            "last_review_summary": (getattr(self.latest, "review", None) or {}).get("summary"),
            "last_review_reasons": (getattr(self.latest, "review", None) or {}).get("reasons", []),
        }
        if self.signal_sampler is not None:
            try:
                stats["media_signals"] = self.signal_sampler.stats()
            except Exception:
                stats["media_signals"] = {}
            with self._signal_lock:
                stats["latest_media_signals"] = dict(self._latest_signals)
            stats["signal_sample_ms"] = self._signal_sample_ms
        return stats
