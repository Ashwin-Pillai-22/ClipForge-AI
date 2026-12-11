"""Turn a buffered live range into a durable LiveClip.

A live clip is a hidden Project + Clip pair, so the existing editor, renderer,
captioner and publisher can be reused unchanged. The raw capture is stored
under ``storage/live/clips`` and is never removed by buffer cleanup.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import settings
from app.core.exceptions import AppError, ConflictError
from app.core.logging import get_logger
from app.db.models import Clip, Job, LiveClip, LiveStreamSession, Project, ViralMomentDetection, utcnow
from app.db.session import session_scope
from app.services.live.rolling_buffer import IncompleteBufferError, RollingBufferManager
from app.services.transcriber import transcript_cache_path
from app.services.video_analyzer import generate_source_thumbnail, probe_media

logger = get_logger("services.live.clip_generator")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


class LiveClipError(AppError):
    pass


class DuplicateClipError(ConflictError):
    code = "LIVE_CLIP_DUPLICATE"


class OverlappingClipError(ConflictError):
    code = "LIVE_CLIP_OVERLAP"


class LiveClipGenerator:
    def __init__(
        self,
        session_id: str,
        buffer: RollingBufferManager,
        *,
        platform: str,
        stream_title: str,
        source_url: str,
    ) -> None:
        self.session_id = session_id
        self.buffer = buffer
        self.platform = platform
        self.stream_title = stream_title[:300]
        self.source_url = source_url

    # ------------------------------------------------------------------
    # Duplicate / overlap guards
    # ------------------------------------------------------------------

    def _existing_ranges(self) -> list[tuple[str, str, float, float]]:
        with session_scope() as db:
            rows = db.execute(
                select(LiveClip.id, LiveClip.mode, LiveClip.start_offset, LiveClip.end_offset).where(
                    LiveClip.session_id == self.session_id, LiveClip.status != "FAILED"
                )
            ).all()
        return [(row[0], row[1], float(row[2]), float(row[3])) for row in rows]

    @staticmethod
    def _distinct_review(signals: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(signals, dict):
            return None
        review = signals.get("review")
        return dict(review) if isinstance(review, dict) else None

    @classmethod
    def _is_distinct_candidate(cls, signals: dict[str, Any] | None) -> bool:
        """True only when a second-stage review found independent corroboration."""

        review = cls._distinct_review(signals)
        if not review:
            return False
        if signals and signals.get("distinct_event"):
            return True
        reasons = review.get("reasons") or []
        return bool(
            review.get("accepted")
            and review.get("cross_signal")
            and not reasons
        )

    def _fit_distinct_window(
        self, start: float, end: float, signals: dict[str, Any] | None
    ) -> tuple[float, float]:
        """Trim a small overlap when signals prove this is a separate event.

        Clips still never overlap: the new window is shifted only while the
        reviewed peak and at least two seconds of footage remain inside it.
        """

        if not self._is_distinct_candidate(signals):
            return start, end
        review = self._distinct_review(signals) or {}
        signal_values = signals or {}
        try:
            anchor = float(
                review.get("anchor")
                or signal_values.get("peak_at")
                or ((start + end) / 2.0)
            )
        except (TypeError, ValueError):
            anchor = (start + end) / 2.0
        if not start <= anchor <= end:
            return start, end
        for _id, _mode, existing_start, existing_end in self._existing_ranges():
            overlap = min(end, existing_end) - max(start, existing_start)
            if overlap <= 0.5:
                continue
            shorter = min(end - start, existing_end - existing_start)
            if shorter <= 0 or overlap / shorter > 0.35:
                return start, end
            if existing_end <= anchor:
                candidate_start = existing_end
                if candidate_start <= anchor and end - candidate_start >= 2.0:
                    start = max(start, candidate_start)
                else:
                    return start, end
            elif anchor <= existing_start:
                candidate_end = existing_start
                if anchor <= candidate_end and candidate_end - start >= 2.0:
                    end = min(end, candidate_end)
                else:
                    return start, end
            else:
                # The peak itself falls inside the existing clip, so this is
                # the same moment even if chat has moved on.
                return start, end
        return round(start, 3), round(end, 3)

    def check_duplicate(self, start: float, end: float, *, mode: str) -> None:
        for _id, existing_mode, existing_start, existing_end in self._existing_ranges():
            # Overlapping clips are rejected for both auto and manual captures:
            # two files covering the same footage are always a duplicate.
            if start < existing_end - 0.5 and end > existing_start + 0.5:
                raise OverlappingClipError(
                    "This range overlaps a clip that already exists.",
                    hint="Open Live Clips to preview the existing clip.",
                    code="LIVE_CLIP_OVERLAP",
                )
            if mode == "manual" and abs(start - existing_start) < 1.0 and abs(end - existing_end) < 1.0:
                raise DuplicateClipError(
                    "An identical manual clip already exists.",
                    hint="Change the duration or wait for new footage.",
                    code="LIVE_CLIP_DUPLICATE",
                )

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------

    def generate(
        self,
        start: float,
        end: float,
        *,
        mode: str = "auto",
        viral_score: float = 0.0,
        potential: str | None = None,
        reason: str | None = None,
        signals: dict[str, Any] | None = None,
        moment_id: str | None = None,
        wait_timeout: float | None = None,
        allow_partial: bool = False,
    ) -> str:
        start = max(0.0, float(start))
        end = float(end)
        if end - start < 2.0:
            raise LiveClipError(
                "A live clip must be at least 2 seconds long.",
                code="LIVE_CLIP_TOO_SHORT",
            )
        if self.buffer is None:
            raise ConflictError(
                "Live capture is not running for this session.",
                hint="Reconnect the stream to capture a new clip.",
                code="LIVE_NOT_CAPTURING",
            )
        if moment_id:
            # Idempotency: a moment can be queued by the background worker and
            # clicked manually at the same time. Reuse the existing clip instead
            # of producing a second file for the same event.
            with session_scope() as db:
                moment = db.get(ViralMomentDetection, moment_id)
                if moment is not None and moment.live_clip_id:
                    existing = db.get(LiveClip, moment.live_clip_id)
                    if existing is not None and existing.file_path and Path(existing.file_path).exists():
                        return existing.id
        start, end = self._fit_distinct_window(start, end, signals)
        self.check_duplicate(start, end, mode=mode)

        timeout = wait_timeout if wait_timeout is not None else settings.live_post_event_sec + 45.0
        if not allow_partial and not self.buffer.wait_for(end, timeout=timeout):
            raise IncompleteBufferError(
                "The post-event footage is not available yet, so no clip was created.",
                earliest=self.buffer.earliest_start(),
                latest=self.buffer.latest_complete_end(),
            )

        # Use the footage that actually exists. A 60s request with 45s buffered
        # becomes a 45s clip when partial capture is allowed; auto clips clamp
        # the pre-event side so a spike near the buffer start still works.
        earliest = self.buffer.earliest_start()
        latest = self.buffer.latest_complete_end()
        requested_start, requested_end = start, end
        if earliest is None or latest is None or latest - earliest < 2.0:
            raise IncompleteBufferError(
                "The rolling buffer has no finalized footage yet; capture is still initializing.",
                earliest=earliest,
                latest=latest,
                hint="Wait for the first complete segments, then clip again.",
                initializing=True,
            )
        logger.info(
            "Preparing live clip %s (mode=%s moment=%s): requested %.1f-%.1f (%.1fs), "
            "available %.1f-%.1f (%.1fs), partial=%s",
            self.session_id,
            mode,
            moment_id or "-",
            requested_start,
            requested_end,
            requested_end - requested_start,
            earliest,
            latest,
            latest - earliest,
            allow_partial,
        )
        # If the requested window does not overlap the usable run at all, no
        # amount of clamping can recover it. Report the true range instead of
        # the old catch-all "Not enough usable footage".
        if requested_end <= earliest or requested_start >= latest:
            raise IncompleteBufferError(
                f"This moment ({requested_start:.1f}-{requested_end:.1f}s) is outside the rolling "
                f"buffer (available {earliest:.1f}-{latest:.1f}s, {latest - earliest:.1f}s). "
                "Its footage has expired or has not arrived yet.",
                earliest=earliest,
                latest=latest,
                hint="Clip a newer moment, or wait for fresh footage.",
            )
        if start < earliest - 1.5:
            if not (allow_partial or mode == "auto"):
                raise IncompleteBufferError(
                    f"Clip start ({start:.1f}s) is older than the rolling buffer ({earliest:.1f}s).",
                    earliest=earliest,
                    latest=latest,
                )
            start = max(0.0, earliest)
        if latest is not None and end > latest + 0.75:
            if not allow_partial:
                raise IncompleteBufferError(
                    f"Waiting for post-event footage (need {end:.1f}s, have {latest:.1f}s).",
                    earliest=earliest,
                    latest=latest,
                )
            end = latest
        if end - start < 2.0:
            raise IncompleteBufferError(
                f"Only {max(0.0, end - start):.1f}s of the requested "
                f"{requested_end - requested_start:.1f}s is usable "
                f"(buffer {earliest:.1f}-{latest:.1f}s = {latest - earliest:.1f}s).",
                earliest=earliest,
                latest=latest,
            )
        # The clamp can move the range onto an existing clip, so check again
        # before assembling anything.
        start, end = self._fit_distinct_window(start, end, signals)
        self.check_duplicate(start, end, mode=mode)

        live_clip_id = _new_id("lvc")
        project_id = _new_id("prj")
        clip_id = _new_id("clip")
        clip_dir = settings.live_clips_dir / live_clip_id
        output = clip_dir / "source.mp4"
        clip_dir.mkdir(parents=True, exist_ok=True)

        try:
            self.buffer.slice(start, end, output, allow_partial=allow_partial)
            # Live clips may be short and may have no audio (some streams carry
            # video-only segments). Validate duration here, but never apply the
            # upload-oriented rules from ``validate_media``.
            info = probe_media(output, validate=False)
            if info.duration < 2.0:
                raise IncompleteBufferError("The assembled live clip is empty.")

            thumbnail = settings.live_thumbnails_dir / f"{live_clip_id}.jpg"
            try:
                generate_source_thumbnail(output, thumbnail, at_seconds=min(1.0, info.duration / 2))
            except Exception:
                # A missing thumbnail must not throw away a valid capture.
                logger.warning("Could not generate thumbnail for live clip %s", live_clip_id, exc_info=True)

            title = self._title(mode, info.duration)
            signals_payload = dict(signals or {})
            signals_payload.setdefault("mode", mode)
            if potential:
                signals_payload.setdefault("potential", potential)
            signals_payload["requested_start"] = round(requested_start, 3)
            signals_payload["requested_end"] = round(requested_end, 3)
            signals_payload["start_offset"] = round(start, 3)
            signals_payload["end_offset"] = round(end, 3)
            signals_payload["clamped"] = bool(
                abs(requested_start - start) > 0.01 or abs(requested_end - end) > 0.01
            )
            reason_text = (reason or "").strip() or None
            if mode == "manual":
                reason_text = reason_text or "Manual capture from the live dashboard."

            detected_at: str | None = None
            if moment_id:
                with session_scope() as db:
                    detected = db.get(ViralMomentDetection, moment_id)
                    if detected is not None and detected.created_at is not None:
                        detected_at = detected.created_at.isoformat()

            with session_scope() as db:
                session = db.get(LiveStreamSession, self.session_id)
                if session is None:
                    raise LiveClipError(
                        "The live session no longer exists.", code="LIVE_SESSION_MISSING"
                    )

                project = Project(
                    id=project_id,
                    title=f"Live clip · {self.stream_title}"[:300],
                    source_type="live",
                    source_url=self.source_url,
                    source_path=str(output),
                    original_filename=output.name,
                    status="QUEUED",
                    duration=info.duration,
                    width=info.width,
                    height=info.height,
                    fps=info.fps,
                    video_codec=info.video_codec,
                    audio_codec=info.audio_codec,
                    audio_channels=info.audio_channels,
                    sample_rate=info.sample_rate,
                    has_audio=info.has_audio,
                    size_bytes=info.size_bytes,
                    thumbnail_path=str(thumbnail) if thumbnail.exists() else None,
                    settings_json={},
                )
                db.add(project)

                clip = Clip(
                    id=clip_id,
                    project_id=project_id,
                    start=0.0,
                    end=info.duration,
                    duration=info.duration,
                    title=title,
                    hook=(reason_text or "")[:280] or None,
                    description=f"Captured from {self.stream_title}"[:2000],
                    category="live",
                    reason=reason_text,
                    transcript="",
                    scores_json={
                        "viral_score": round(float(viral_score), 1),
                        "live": signals_payload,
                    },
                    composite_score=round(float(viral_score), 1),
                    warnings_json=[],
                    status="APPROVED",
                    render_settings_json={},
                    mood_json={},
                )
                db.add(clip)

                live_clip = LiveClip(
                    id=live_clip_id,
                    session_id=self.session_id,
                    project_id=project_id,
                    clip_id=clip_id,
                    title=title,
                    platform=self.platform,
                    stream_title=self.stream_title,
                    source_url=self.source_url,
                    mode=mode,
                    start_offset=round(start, 3),
                    end_offset=round(end, 3),
                    duration=round(info.duration, 3),
                    viral_score=round(float(viral_score), 1),
                    potential=potential,
                    reason=reason_text,
                    signals_json=signals_payload,
                    status="PROCESSING",
                    processing_status="QUEUED",
                    file_path=str(output),
                    thumbnail_path=str(thumbnail) if thumbnail.exists() else None,
                    size_bytes=info.size_bytes,
                    width=info.width,
                    height=info.height,
                )
                db.add(live_clip)
                # Flush the new clip row before pointing the moment at it.
                # SQLite enforces the ``viral_moment_detections.live_clip_id``
                # foreign key immediately, and the unit of work does not
                # guarantee INSERT-before-UPDATE ordering across these tables.
                db.flush()

                if moment_id:
                    moment = db.get(ViralMomentDetection, moment_id)
                    if moment is not None:
                        moment.status = "CLIPPED"
                        moment.live_clip_id = live_clip_id
                        moment.error = None

                db.add(
                    Job(
                        project_id=project_id,
                        kind="live_clip",
                        status="QUEUED",
                        stage="QUEUED",
                        progress=0.0,
                        message="Queued live clip preparation",
                        payload_json={
                            "live_clip_id": live_clip_id,
                            "moment_id": moment_id,
                            "detected_at": detected_at,
                            "captured_at": utcnow().isoformat(),
                            "queued_at": utcnow().isoformat(),
                            "media_info": info.to_dict(),
                            "thumbnail_path": str(thumbnail) if thumbnail.exists() else None,
                            "priority": round(float(viral_score), 1),
                        },
                    )
                )
        except Exception:
            shutil.rmtree(clip_dir, ignore_errors=True)
            raise

        # Imported lazily: workers.runtime imports the processing worker, which
        # imports shared media services. Keeping this out of module import time
        # avoids a cycle when the live manager starts with the app.
        from app.workers.runtime import get_queue

        get_queue().notify()
        logger.info(
            "Created live clip %s (session=%s mode=%s range=%.1f-%.1f)",
            live_clip_id,
            self.session_id,
            mode,
            start,
            end,
        )
        return live_clip_id

    def _title(self, mode: str, duration: float) -> str:
        base = self.stream_title.strip() or "Live stream"
        prefix = "Live moment" if mode == "auto" else "Manual live clip"
        return f"{prefix} · {base} · {int(round(duration))}s"[:300]

    # ------------------------------------------------------------------
    # Deletion
    # ------------------------------------------------------------------

    @staticmethod
    def delete_clip(live_clip_id: str) -> bool:
        """Remove a live clip and its hidden project/renders. Buffer is untouched."""
        with session_scope() as db:
            live_clip = db.get(LiveClip, live_clip_id)
            if live_clip is None:
                return False
            clip = db.get(Clip, live_clip.clip_id)
            project = db.get(Project, live_clip.project_id)
            paths: list[Path] = []
            if live_clip.file_path:
                paths.append(Path(live_clip.file_path))
            if live_clip.thumbnail_path:
                paths.append(Path(live_clip.thumbnail_path))
            if clip is not None:
                if clip.output_path:
                    paths.append(Path(clip.output_path))
                if clip.thumbnail_path:
                    paths.append(Path(clip.thumbnail_path))
            if project is not None:
                if project.source_path:
                    paths.append(Path(project.source_path))
                if project.thumbnail_path:
                    paths.append(Path(project.thumbnail_path))
                paths.append(settings.transcripts_dir / f"{project.id}.json")
                paths.append(settings.audio_dir / f"{project.id}.wav")
                if project.source_path:
                    paths.append(transcript_cache_path(Path(project.source_path)))
            paths.append(settings.clips_dir / live_clip.clip_id)

            moments = db.execute(
                select(ViralMomentDetection).where(ViralMomentDetection.live_clip_id == live_clip_id)
            ).scalars().all()
            for moment in moments:
                moment.live_clip_id = None
                if moment.status == "CLIPPED":
                    moment.status = "SKIPPED"
            db.delete(live_clip)
            if clip is not None:
                db.delete(clip)
            if project is not None:
                db.delete(project)

        for path in paths:
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                logger.debug("Could not remove live clip file %s", path, exc_info=True)
        return True
