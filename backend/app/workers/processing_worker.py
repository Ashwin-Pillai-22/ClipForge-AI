"""Processing worker: the analyze and render state machines."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import settings
from app.core.exceptions import AppError, CancelledError, LLMError
from app.core.logging import JobLog, get_logger
from app.core.progress import ProgressReporter
from app.db.models import Clip, Job, LiveClip, Project, Transcript, utcnow
from app.db.session import session_scope
from app.services import auto_edit
from app.services.decision_log import record_decision_event
from app.services.audio_extractor import extract_audio
from app.services.clip_ranker import rank_candidates_with_diagnostics
from app.services.export_manager import export_filename
from app.services.facecam_detector import ensure_detection, resolve_render_plan
from app.services.feedback import load_feedback_profile
from app.services.media_signals import MediaSignalProfile
from app.services.llm.factory import get_provider
from app.services.metadata_generator import get_metadata_service
from app.services.moment_detector import detect_moments
from app.services.mood_detector import detect_moods, heuristic_mood, resolve_mood_for_render
from app.services.transcriber import (
    TranscriptionResult,
    cache_transcript,
    load_cached_transcript,
    save_transcript,
    transcribe,
    unload_model,
)
from app.services.video_analyzer import (
    MediaInfo,
    check_disk_space,
    generate_source_thumbnail,
    probe_media,
)
from app.services.video_editor import render_clip, resolve_output_size

logger = get_logger("workers.processing")

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}


class JobCancelled(Exception):
    pass


def _get_job(job_id: str) -> tuple[Job | None, Project | None]:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return None, None
        project = db.get(Project, job.project_id)
        db.expunge(job)
        if project is not None:
            db.expunge(project)
        return job, project


def _update_job(job_id: str, **fields: Any) -> None:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        for key, value in fields.items():
            setattr(job, key, value)


def _elapsed_ms(iso_timestamp: str | None) -> float | None:
    """Wall-clock milliseconds since an ISO timestamp recorded by a producer."""

    if not iso_timestamp:
        return None
    try:
        moment = datetime.fromisoformat(str(iso_timestamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - moment).total_seconds() * 1000.0)


def _transcribe_with_cache(
    audio_path: Path,
    *,
    duration_hint: float,
    progress: ProgressReporter | None,
    cancel_event: threading.Event | None,
    language: str | None,
    timings: dict[str, Any],
) -> TranscriptionResult:
    """Reuse a transcript only when the exact audio bytes and ASR settings match."""

    started = time.perf_counter()
    cached = load_cached_transcript(audio_path, language=language)
    lookup_ms = (time.perf_counter() - started) * 1000.0
    timings["transcript_cache_lookup_ms"] = round(lookup_ms, 1)
    if cached is not None:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Cancelled before cached transcript could be used.")
        if progress is not None:
            progress.total = max(float(cached.duration or duration_hint), 1.0)
            progress.update(progress.total, message="Transcript cache hit")
        timings["transcript_cache"] = "hit"
        timings["transcription_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        return cached

    timings["transcript_cache"] = "miss"
    result = transcribe(
        audio_path,
        duration_hint=duration_hint,
        progress=progress,
        cancel_event=cancel_event,
        language=language,
    )
    try:
        cache_transcript(result, audio_path, language=language)
    except Exception:  # pragma: no cover - caching must never fail a job
        logger.debug("Could not persist transcript cache for %s", audio_path, exc_info=True)
    timings["transcription_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return result


def _append_log(job_id: str, entry: dict[str, Any]) -> None:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        logs = list(job.logs_json or [])
        logs.append(entry)
        job.logs_json = logs[-250:]


class _Context:
    """Per-job logging + progress persistence."""

    def __init__(
        self,
        job_id: str,
        cancel_event: threading.Event,
        pause_event: threading.Event | None = None,
    ):
        self.job_id = job_id
        self.cancel_event = cancel_event
        self.pause_event = pause_event
        self._pause_logged = False
        self.log = JobLog(job_id)

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise JobCancelled("Cancelled by user")

    def checkpoint(self) -> None:
        """Check cancellation, then block here while the job is paused.

        Pausing happens at the same safe boundaries as cancellation, so no
        half-written transcript or render is produced. Resume simply clears the
        event; the worker continues with the exact progress already persisted.
        """
        self.check_cancel()
        if self.pause_event is None or not self.pause_event.is_set():
            return
        if not self._pause_logged:
            _update_job(self.job_id, status="PAUSED", stage="PAUSED", message="Paused by user")
            self.info("Job paused by user")
            self._pause_logged = True
        while self.pause_event.is_set() and not self.cancel_event.is_set():
            self.pause_event.wait(0.5)
        self.check_cancel()

    def info(self, message: str, *args: Any, **extra: Any) -> None:
        if args:
            message = message % args
        entry = self.log.info(message, **extra)
        _append_log(self.job_id, entry)

    def warning(self, message: str, *args: Any, **extra: Any) -> None:
        if args:
            message = message % args
        entry = self.log.warning(message, **extra)
        _append_log(self.job_id, entry)

    def error(self, message: str, *args: Any, **extra: Any) -> None:
        if args:
            message = message % args
        entry = self.log.error(message, **extra)
        _append_log(self.job_id, entry)

    def debug(self, message: str, *args: Any, **extra: Any) -> None:
        if args:
            message = message % args
        entry = self.log.debug(message, **extra)

    def progress_cb(self, stage: str, ratio: float, message: str) -> None:
        # ProgressReporter swallows callback exceptions by design; cancel is
        # still enforced by the reporter's own cancel_event. The checkpoint is
        # here so a pause request blocks at the next real progress update.
        self.checkpoint()
        _update_job(
            self.job_id,
            stage=stage,
            progress=round(max(0.0, min(1.0, ratio)) * 100, 1),
            message=message[:480],
        )

    def reporter(self, stage: str, total: float, start_ratio: float, end_ratio: float, message: str = "") -> ProgressReporter:
        return ProgressReporter(
            stage,
            total,
            on_update=self.progress_cb,
            cancel_event=self.cancel_event,
            start_ratio=start_ratio,
            end_ratio=end_ratio,
            message=message,
        )


# ---------------------------------------------------------------------------
# Analyze pipeline
# ---------------------------------------------------------------------------


def process_job(
    job_id: str,
    cancel_event: threading.Event,
    pause_event: threading.Event | None = None,
) -> None:
    job, project = _get_job(job_id)
    if job is None or project is None:
        logger.error("Job %s or its project no longer exists", job_id)
        return

    ctx = _Context(job_id, cancel_event, pause_event)
    _update_job(job_id, attempts=job.attempts + 1, started_at=utcnow(), error=None, hint=None, error_code=None)

    try:
        if job.kind == "render":
            _run_render(job_id, ctx)
        elif job.kind == "live_clip":
            _run_live_clip(job_id, ctx)
        else:
            _run_analyze(job_id, ctx)
    except JobCancelled:
        ctx.warning("Job cancelled by user")
        _update_job(
            job_id,
            status="CANCELLED",
            stage="CANCELLED",
            message="Cancelled",
            finished_at=utcnow(),
        )
        _reset_rendering_clips(job_id)
    except CancelledError:
        ctx.warning("Job cancelled by user")
        _update_job(job_id, status="CANCELLED", stage="CANCELLED", message="Cancelled", finished_at=utcnow())
        _reset_rendering_clips(job_id)
    except AppError as exc:
        ctx.error(f"{exc.code}: {exc.message}", detail=exc.detail)
        _update_job(
            job_id,
            status="FAILED",
            stage="FAILED",
            message=exc.message[:480],
            error=exc.message,
            error_code=exc.code,
            hint=exc.hint,
            finished_at=utcnow(),
        )
        _mark_project_failed(project.id, exc.message)
        _reset_rendering_clips(job_id)
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Unhandled error in job %s", job_id)
        ctx.error(f"Unexpected error: {exc}")
        _update_job(
            job_id,
            status="FAILED",
            stage="FAILED",
            message="Unexpected processing error",
            error=str(exc),
            error_code="INTERNAL_ERROR",
            hint="Check the backend console for the full traceback.",
            finished_at=utcnow(),
        )
        _mark_project_failed(project.id, str(exc))
        _reset_rendering_clips(job_id)
    finally:
        # Guarantee native Whisper memory is released even when a job fails.
        if job.kind != "render":
            unload_model()


def _mark_project_failed(project_id: str, message: str) -> None:
    with session_scope() as db:
        project = db.get(Project, project_id)
        if project is not None:
            project.status = "FAILED"
            project.error = message[:1000]


def _reset_rendering_clips(job_id: str) -> None:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        clip_ids = (job.payload_json or {}).get("clip_ids") or []
        if not clip_ids:
            return
        clips = db.execute(select(Clip).where(Clip.id.in_(clip_ids), Clip.status == "RENDERING")).scalars().all()
        for clip in clips:
            clip.status = "APPROVED"


def _run_analyze(job_id: str, ctx: _Context) -> None:
    job, project = _get_job(job_id)
    if job is None or project is None:
        raise AppError("Project for this job no longer exists.", code="PROJECT_MISSING")

    ctx.info("Starting analysis", project=project.id)
    timings: dict[str, Any] = {}
    job_started = time.perf_counter()
    if job.created_at is not None:
        timings["job_wait_ms"] = round(_elapsed_ms(job.created_at.isoformat()) or 0.0, 1)
    _update_job(job_id, status="ANALYZING", stage="ANALYZING", progress=1.0, message="Validating media")
    with session_scope() as db:
        project_row = db.get(Project, project.id)
        if project_row is not None:
            project_row.status = "ANALYZING"
            project_row.error = None

    source_path = Path(project.source_path or "")
    if not source_path.exists():
        raise AppError(
            "The uploaded source video is missing from storage.",
            hint="Re-upload the video and start analysis again.",
            code="SOURCE_MISSING",
        )

    # 1. Probe + validate -----------------------------------------------------
    probe_started = time.perf_counter()
    info = probe_media(source_path)
    timings["probe_ms"] = round((time.perf_counter() - probe_started) * 1000.0, 1)
    check_disk_space(info.size_bytes * 2)
    ctx.info(
        "Media probed",
        duration=info.duration,
        resolution=f"{info.width}x{info.height}",
        fps=info.fps,
        audio=info.has_audio,
    )

    thumbnail_path = settings.thumbnails_dir / f"{project.id}.jpg"
    thumbnail_started = time.perf_counter()
    generate_source_thumbnail(source_path, thumbnail_path)
    timings["thumbnail_ms"] = round((time.perf_counter() - thumbnail_started) * 1000.0, 1)
    with session_scope() as db:
        row = db.get(Project, project.id)
        if row is not None:
            row.duration = info.duration
            row.width = info.width
            row.height = info.height
            row.fps = info.fps
            row.video_codec = info.video_codec
            row.audio_codec = info.audio_codec
            row.audio_channels = info.audio_channels
            row.sample_rate = info.sample_rate
            row.has_audio = info.has_audio
            row.size_bytes = info.size_bytes
            row.thumbnail_path = str(thumbnail_path) if thumbnail_path.exists() else None

    # 1b. Facecam detection (non-fatal, cached by source fingerprint) --------
    try:
        with session_scope() as db:
            row = db.get(Project, project.id)
            if row is not None:
                state = ensure_detection(row)
                row.facecam_json = state
                detection = state.get("detection") or {}
        ctx.info(
            "Facecam analysis",
            composition=detection.get("composition"),
            detected=detection.get("detected"),
            method=detection.get("method"),
        )
    except Exception as exc:  # pragma: no cover - detection is best effort
        ctx.warning("Facecam detection skipped: %s", exc)

    ctx.checkpoint()

    # 2. Audio extraction ----------------------------------------------------
    ctx.info("Extracting audio track")
    audio_started = time.perf_counter()
    audio_path = extract_audio(source_path, settings.audio_dir / f"{project.id}.wav")
    timings["audio_extraction_ms"] = round((time.perf_counter() - audio_started) * 1000.0, 1)
    _update_job(job_id, progress=6.0, message="Audio extracted")

    # 2b. Media intensity profile (cached per source) ------------------------
    media_profile = MediaSignalProfile(source_path, audio_path)
    try:
        if media_profile.ensure():
            ctx.info("Media signals extracted", **media_profile.stats())
        else:
            ctx.warning("No measurable media signals were available for this source")
    except Exception as exc:  # pragma: no cover - signals are best effort
        ctx.warning("Media signal extraction skipped: %s", exc)

    # 3. Transcription -------------------------------------------------------
    _update_job(job_id, status="TRANSCRIBING", stage="TRANSCRIBING", progress=8.0, message="Loading transcription model")
    ctx.info("Starting transcription", model=settings.whisper_model)
    timings["audio_to_transcription_ms"] = round((time.perf_counter() - job_started) * 1000.0, 1)
    reporter = ctx.reporter("TRANSCRIBING", total=max(info.duration, 1), start_ratio=0.08, end_ratio=0.55)
    analysis_settings = project.settings_json or {}
    language = analysis_settings.get("language") or None
    result = _transcribe_with_cache(
        audio_path,
        duration_hint=info.duration,
        progress=reporter,
        cancel_event=ctx.cancel_event,
        language=language,
        timings=timings,
    )
    ctx.info(
        "Transcription complete",
        language=result.language,
        segments=len(result.segments),
        words=len(result.words),
        device=result.device,
    )

    transcript_processing_started = time.perf_counter()
    transcript_path = save_transcript(result, settings.transcripts_dir / f"{project.id}.json")
    with session_scope() as db:
        existing = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
        if existing is None:
            existing = Transcript(project_id=project.id)
            db.add(existing)
        existing.language = result.language
        existing.language_probability = result.language_probability
        existing.duration = result.duration
        existing.model = result.model
        existing.segments_json = result.segments
        existing.words_json = result.words
        existing.path = str(transcript_path)
        project_row = db.get(Project, project.id)
        if project_row is not None:
            project_row.language = result.language
    timings["transcript_processing_ms"] = round(
        (time.perf_counter() - transcript_processing_started) * 1000.0, 1
    )

    ctx.checkpoint()

    # Whisper and the LLM must not be resident at the same time on a 16 GB
    # machine. Release the transcription model before Ollama loads its weights.
    ctx.info("Unloading transcription model to free memory for the LLM")
    unload_model()

    # 4. Highlight detection -------------------------------------------------
    _update_job(job_id, status="DETECTING_CLIPS", stage="DETECTING_CLIPS", progress=56.0, message="Preparing AI analysis")
    provider = get_provider()
    healthy, health_message = provider.health()
    ctx.info("LLM provider health", provider=getattr(provider, "name", "?"), ok=healthy, detail=health_message)
    if not healthy:
        raise LLMError(
            "The language model is not available, so clip detection cannot run.",
            detail=health_message,
            hint=health_message,
        )

    min_sec = float(analysis_settings.get("target_min_sec", settings.target_clip_min_sec))
    max_sec = float(analysis_settings.get("target_max_sec", settings.target_clip_max_sec))
    max_clips = int(analysis_settings.get("max_clips", settings.max_candidates))
    sensitivity_level = str(analysis_settings.get("sensitivity_level", settings.detection_sensitivity))
    style = str(analysis_settings.get("style", "auto"))
    user_prompt = analysis_settings.get("prompt")

    detection_started = time.perf_counter()
    detection = detect_moments(
        result.segments,
        provider=provider,
        min_sec=min_sec,
        max_sec=max_sec,
        max_clips=max_clips,
        style=style,
        user_prompt=user_prompt,
        language=result.language,
        sensitivity_level=sensitivity_level,
        media_profile=media_profile,
        progress=ctx.reporter("DETECTING_CLIPS", total=1, start_ratio=0.56, end_ratio=0.88),
        cancel_event=ctx.cancel_event,
    )
    timings["event_detection_ms"] = round((time.perf_counter() - detection_started) * 1000.0, 1)
    ctx.info(
        "AI detection complete",
        candidates=len(detection.candidates),
        chunks=detection.chunks,
        model=detection.model,
    )

    # 5. Ranking -------------------------------------------------------------
    _update_job(job_id, status="RANKING_CLIPS", stage="RANKING_CLIPS", progress=90.0, message="Scoring and de-duplicating clips")
    ctx.checkpoint()
    feedback_profile = load_feedback_profile()
    ranking_started = time.perf_counter()
    strict_review = bool(analysis_settings.get("strict_review", True))
    ranked, ranking_decisions = rank_candidates_with_diagnostics(
        detection.candidates,
        result.segments,
        min_sec=min_sec,
        max_sec=max_sec,
        max_clips=max_clips,
        sensitivity_level=sensitivity_level,
        feedback=feedback_profile,
        reject_weak=strict_review,
    )
    timings["ranking_ms"] = round((time.perf_counter() - ranking_started) * 1000.0, 1)
    rejected_decisions = [row for row in ranking_decisions if row.get("decision") == "reject"]
    ctx.info(
        "Ranking decisions",
        inspected=len(ranking_decisions),
        kept=len(ranked),
        rejected=len(rejected_decisions),
        strict_review=strict_review,
    )
    for record in ranking_decisions:
        ctx.info(
            "Candidate decision",
            index=record.get("index"),
            title=record.get("title"),
            decision=record.get("decision"),
            reason=record.get("reason"),
            final_score=record.get("final_score"),
        )
        if record.get("decision") == "reject":
            record_decision_event(
                event_type="candidate_rejected",
                decision="rejected",
                source="auto",
                reason=str(record.get("reason") or "weak_moment")[:1000],
                project_id=project.id,
                after={
                    "candidate_index": record.get("index"),
                    "final_score": record.get("final_score"),
                    "evaluation": record.get("evaluation") or {},
                },
            )
    if not ranked:
        raise AppError(
            "The AI did not find any clips that pass validation.",
            hint=(
                "Try a longer video with clear spoken content, widen the target duration range, "
                "or lower the duration requirements in project settings."
            ),
            code="NO_VALID_CLIPS",
        )
    ctx.info(
        "Ranked clips",
        kept=len(ranked),
        dropped=len(detection.candidates) - len(ranked),
        sensitivity=sensitivity_level,
        feedback_samples=feedback_profile.sample_count,
    )

    # 5b. Mood detection -----------------------------------------------------
    # One batched call for every selected clip. A model failure falls back to a
    # deterministic heuristic and never blocks analysis.
    mood_started = time.perf_counter()
    mood_result = detect_moods(
        [clip.transcript or "" for clip in ranked],
        provider=provider,
        titles=[clip.title for clip in ranked],
        language=result.language,
    )
    timings["mood_detection_ms"] = round((time.perf_counter() - mood_started) * 1000.0, 1)
    ctx.info(
        "Mood detection complete",
        model=mood_result.model,
        fallback=mood_result.used_fallback,
        moods=", ".join(mood.mood for mood in mood_result.moods),
    )

    # 6. Persist -------------------------------------------------------------
    with session_scope() as db:
        stale = db.execute(
            select(Clip).where(
                Clip.project_id == project.id,
                Clip.status.in_(["SUGGESTED", "REJECTED", "APPROVED", "FAILED"]),
            )
        ).scalars().all()
        for clip in stale:
            db.delete(clip)
        db.flush()

        for index, ranked_clip in enumerate(ranked):
            mood = mood_result.moods[index] if index < len(mood_result.moods) else None
            scores = dict(ranked_clip.scores)
            scores["potential"] = ranked_clip.potential
            scores["media_signals"] = ranked_clip.media_signals
            scores["decision"] = ranked_clip.decision
            clip = Clip(
                project_id=project.id,
                start=ranked_clip.start,
                end=ranked_clip.end,
                duration=ranked_clip.duration,
                title=ranked_clip.title,
                hook=ranked_clip.hook,
                description=ranked_clip.description,
                category=ranked_clip.category,
                reason=ranked_clip.reason,
                transcript=ranked_clip.transcript,
                opening_line=ranked_clip.opening_line,
                closing_line=ranked_clip.closing_line,
                scores_json=scores,
                composite_score=ranked_clip.composite_score,
                potential=ranked_clip.potential,
                warnings_json=ranked_clip.warnings,
                status="SUGGESTED",
                render_settings_json={},
                mood_json=mood.model_dump() if mood is not None else {},
            )
            db.add(clip)

        project_row = db.get(Project, project.id)
        if project_row is not None:
            project_row.status = "READY"
            project_row.error = None

    ctx.info("Saved clip suggestions", count=len(ranked))
    timings["job_total_ms"] = round((time.perf_counter() - job_started) * 1000.0, 1)
    ctx.info("Stage timings (ms)", **{key: value for key, value in timings.items() if isinstance(value, (int, float))})
    _update_job(
        job_id,
        status="COMPLETED",
        stage="COMPLETED",
        progress=100.0,
        message=f"Found {len(ranked)} clip suggestion(s)",
        payload_json={
            **(job.payload_json or {}),
            "timings_ms": timings,
            "ranking_decisions": ranking_decisions,
        },
        finished_at=utcnow(),
    )

    # Automatic editing is a fast DB-only enqueue. It runs after analysis has
    # committed so the durable scheduler can pick it up; failures here never
    # fail the analysis job.
    with session_scope() as db:
        ids = list(
            db.execute(
                select(Clip.id).where(
                    Clip.project_id == project.id, Clip.status == "SUGGESTED"
                )
            ).scalars().all()
        )
        auto_edit.enqueue_from_worker(db, project.id, ids, "analysis")


# ---------------------------------------------------------------------------
# Live clip preparation
# ---------------------------------------------------------------------------


def _fail_live_clip(live_clip_id: str, message: str) -> None:
    with session_scope() as db:
        live_clip = db.get(LiveClip, live_clip_id)
        if live_clip is None:
            return
        live_clip.status = "FAILED"
        live_clip.processing_status = "FAILED"
        live_clip.processing_error = message[:2000]
        project = db.get(Project, live_clip.project_id)
        if project is not None:
            project.status = "FAILED"
            project.error = message[:1000]


def _merge_live_timings(live_clip_id: str, timings: dict[str, Any]) -> None:
    """Attach stage timings to the live clip without changing its schema."""

    with session_scope() as db:
        live_clip = db.get(LiveClip, live_clip_id)
        if live_clip is None:
            return
        signals = dict(live_clip.signals_json or {})
        signals["latency_ms"] = {
            **(signals.get("latency_ms") or {}),
            **{key: value for key, value in timings.items() if isinstance(value, (int, float))},
        }
        if timings.get("transcript_cache"):
            signals["transcript_cache"] = timings["transcript_cache"]
        live_clip.signals_json = signals


def _run_live_clip(job_id: str, ctx: _Context) -> None:
    """Probe, thumbnail, transcribe and mood-tag a captured live clip.

    The hidden Project/Clip pair already exists. This job makes the clip
    editable and renderable by the existing pipeline (which requires a
    Transcript row) without running highlight detection.
    """
    job, project = _get_job(job_id)
    if job is None or project is None:
        raise AppError("Project for this job no longer exists.", code="PROJECT_MISSING")
    payload = dict(job.payload_json or {})
    live_clip_id = str(payload.get("live_clip_id") or "")
    if not live_clip_id:
        raise AppError("This live clip job has no clip id.", code="LIVE_CLIP_ID_MISSING")

    timings: dict[str, Any] = {}
    job_started = time.perf_counter()
    queued_at = payload.get("queued_at") or (job.created_at.isoformat() if job.created_at else None)
    timings["job_wait_ms"] = round(_elapsed_ms(queued_at) or 0.0, 1)
    if payload.get("detected_at"):
        timings["moment_to_job_ms"] = round(_elapsed_ms(payload["detected_at"]) or 0.0, 1)
    if payload.get("captured_at"):
        timings["capture_to_job_ms"] = round(_elapsed_ms(payload["captured_at"]) or 0.0, 1)

    source_path = Path(project.source_path or "")
    if not source_path.exists():
        message = "The captured live clip file is missing from storage."
        _fail_live_clip(live_clip_id, message)
        raise AppError(
            message,
            hint="Capture the moment again while the stream is live.",
            code="SOURCE_MISSING",
        )

    def _record_partial_timings() -> None:
        timings["job_total_ms"] = round((time.perf_counter() - job_started) * 1000.0, 1)
        try:
            _merge_live_timings(live_clip_id, timings)
        except Exception:  # pragma: no cover - metrics must never mask the error
            logger.debug("Could not record partial live clip timings", exc_info=True)

    try:
        _update_job(
            job_id,
            status="ANALYZING",
            stage="ANALYZING",
            progress=2.0,
            message="Probing live clip",
        )
        # The generator already probed and thumbnailed this exact source. Reuse
        # those results instead of paying for the same FFmpeg work again.
        info: MediaInfo | None = None
        payload_info = payload.get("media_info")
        if isinstance(payload_info, dict):
            try:
                info = MediaInfo(**dict(payload_info))
            except TypeError:
                info = None
        if info is None:
            probe_started = time.perf_counter()
            info = probe_media(source_path, validate=False)
            timings["probe_ms"] = round((time.perf_counter() - probe_started) * 1000.0, 1)
            timings["probe_source"] = "worker"
        else:
            timings["probe_ms"] = 0.0
            timings["probe_source"] = "capture"
        check_disk_space(info.size_bytes)

        with session_scope() as db:
            existing_live_clip = db.get(LiveClip, live_clip_id)
            thumbnail_candidates = [payload.get("thumbnail_path")]
            if existing_live_clip is not None:
                thumbnail_candidates.append(existing_live_clip.thumbnail_path)
            reused_thumbnail = next(
                (
                    Path(candidate)
                    for candidate in thumbnail_candidates
                    if candidate and Path(candidate).exists()
                ),
                None,
            )
        thumbnail_path = reused_thumbnail or (settings.thumbnails_dir / f"{project.id}.jpg")
        if reused_thumbnail is not None:
            timings["thumbnail_ms"] = 0.0
            timings["thumbnail_source"] = "capture"
        else:
            thumbnail_started = time.perf_counter()
            generate_source_thumbnail(source_path, thumbnail_path)
            timings["thumbnail_ms"] = round((time.perf_counter() - thumbnail_started) * 1000.0, 1)
            timings["thumbnail_source"] = "worker"

        with session_scope() as db:
            row = db.get(Project, project.id)
            if row is not None:
                row.duration = info.duration
                row.width = info.width
                row.height = info.height
                row.fps = info.fps
                row.video_codec = info.video_codec
                row.audio_codec = info.audio_codec
                row.audio_channels = info.audio_channels
                row.sample_rate = info.sample_rate
                row.has_audio = info.has_audio
                row.size_bytes = info.size_bytes
                row.thumbnail_path = str(thumbnail_path) if thumbnail_path.exists() else None
            live_clip = db.get(LiveClip, live_clip_id)
            if live_clip is not None:
                live_clip.status = "PROCESSING"
                live_clip.processing_status = "ANALYZING"
                live_clip.processing_error = None
                live_clip.width = info.width
                live_clip.height = info.height
                live_clip.size_bytes = info.size_bytes
                if thumbnail_path.exists():
                    live_clip.thumbnail_path = str(thumbnail_path)

        ctx.checkpoint()
        _update_job(
            job_id,
            status="TRANSCRIBING",
            stage="TRANSCRIBING",
            progress=20.0,
            message="Transcribing live clip",
        )
        transcript_text = ""
        result: TranscriptionResult | None = None
        if info.has_audio:
            try:
                audio_started = time.perf_counter()
                audio_path = extract_audio(source_path, settings.audio_dir / f"{project.id}.wav")
                timings["audio_extraction_ms"] = round(
                    (time.perf_counter() - audio_started) * 1000.0, 1
                )
                if payload.get("captured_at"):
                    timings["capture_to_transcription_ms"] = round(
                        _elapsed_ms(payload["captured_at"]) or 0.0, 1
                    )
                reporter = ctx.reporter(
                    "TRANSCRIBING", total=max(info.duration, 1), start_ratio=0.2, end_ratio=0.9
                )
                result = _transcribe_with_cache(
                    audio_path,
                    duration_hint=info.duration,
                    progress=reporter,
                    cancel_event=ctx.cancel_event,
                    language=None,
                    timings=timings,
                )
                transcript_started = time.perf_counter()
                transcript_path = save_transcript(
                    result, settings.transcripts_dir / f"{project.id}.json"
                )
                with session_scope() as db:
                    existing = db.execute(
                        select(Transcript).where(Transcript.project_id == project.id)
                    ).scalar_one_or_none()
                    if existing is None:
                        existing = Transcript(project_id=project.id)
                        db.add(existing)
                    existing.language = result.language
                    existing.language_probability = result.language_probability
                    existing.duration = result.duration
                    existing.model = result.model
                    existing.segments_json = result.segments
                    existing.words_json = result.words
                    existing.path = str(transcript_path)
                    row = db.get(Project, project.id)
                    if row is not None:
                        row.language = result.language
                timings["transcript_processing_ms"] = round(
                    (time.perf_counter() - transcript_started) * 1000.0, 1
                )
                transcript_text = " ".join(
                    str(segment.get("text") or "").strip() for segment in result.segments
                ).strip()
            except CancelledError:
                raise
            except Exception as exc:
                # Captions are valuable but not mandatory: a clip with no
                # transcript can still be edited, reframed and rendered without
                # captions. Record the failure and continue.
                ctx.warning("Live clip transcription skipped: %s", exc)
                timings["transcript_error"] = str(exc)[:300]

        unload_model()
        metadata_started = time.perf_counter()
        with session_scope() as db:
            live_clip = db.get(LiveClip, live_clip_id)
            clip = db.get(Clip, live_clip.clip_id) if live_clip is not None else None
            if live_clip is None or clip is None:
                raise AppError("The live clip no longer exists.", code="LIVE_CLIP_MISSING")
            words = len(result.words) if result is not None else 0
            wpm = (words / (info.duration / 60.0)) if info.duration > 0 and words else None
            mood = heuristic_mood(
                transcript_text,
                title=clip.title,
                wpm=wpm,
                model=result.model if result is not None else None,
            )
            clip.transcript = transcript_text
            clip.mood_json = mood.model_dump()
            clip.hook = clip.hook or (
                " ".join(transcript_text.split()[:12]) if transcript_text else None
            )
            scores = dict(clip.scores_json or {})
            scores["transcript_words"] = words
            clip.scores_json = scores
            live_clip.status = "READY"
            live_clip.processing_status = "COMPLETED"
            live_clip.processing_error = None
            timings["clip_metadata_ms"] = round(
                (time.perf_counter() - metadata_started) * 1000.0, 1
            )
            timings["job_total_ms"] = round((time.perf_counter() - job_started) * 1000.0, 1)
            timings["moment_to_ready_ms"] = round(
                _elapsed_ms(payload.get("detected_at") or payload.get("captured_at")) or 0.0, 1
            )
            signals = dict(live_clip.signals_json or {})
            signals["latency_ms"] = {
                key: value for key, value in timings.items() if isinstance(value, (int, float))
            }
            if timings.get("transcript_cache"):
                signals["transcript_cache"] = timings["transcript_cache"]
            live_clip.signals_json = signals
            project_row = db.get(Project, project.id)
            if project_row is not None:
                project_row.status = "READY"
                project_row.error = None

        ctx.info("Stage timings (ms)", **{key: value for key, value in timings.items() if isinstance(value, (int, float))})
        _update_job(
            job_id,
            status="COMPLETED",
            stage="COMPLETED",
            progress=100.0,
            message="Live clip ready",
            payload_json={**payload, "timings_ms": timings},
            finished_at=utcnow(),
        )
        with session_scope() as db:
            row = db.get(LiveClip, live_clip_id)
            if row is not None and row.clip_id:
                auto_edit.enqueue_from_worker(db, project.id, [row.clip_id], "live_clip")
        ctx.info("Live clip prepared", clip=live_clip_id, words=len(result.words) if result else 0)
    except JobCancelled:
        _record_partial_timings()
        _fail_live_clip(live_clip_id, "Live clip preparation was cancelled.")
        raise
    except CancelledError:
        _record_partial_timings()
        _fail_live_clip(live_clip_id, "Live clip preparation was cancelled.")
        raise
    except AppError as exc:
        _record_partial_timings()
        _fail_live_clip(live_clip_id, f"{exc.message} {exc.hint or ''}".strip())
        raise
    except Exception as exc:  # pragma: no cover - defensive
        _record_partial_timings()
        _fail_live_clip(live_clip_id, str(exc))
        raise


# ---------------------------------------------------------------------------
# Render pipeline
# ---------------------------------------------------------------------------


def _source_fingerprint(path: Path) -> dict[str, int]:
    stat = path.stat()
    return {"size": int(stat.st_size), "mtime_ns": int(stat.st_mtime_ns)}


def _render_is_current(
    clip_row: Clip,
    *,
    output_path: Path,
    source_path: Path,
    settings_dict: dict[str, Any],
) -> bool:
    """True when a verified render already matches this exact source/settings."""

    if clip_row.status != "COMPLETED" or not clip_row.output_path:
        return False
    try:
        if not output_path.exists() or output_path.stat().st_size <= 0:
            return False
        if _source_fingerprint(source_path) != (clip_row.scores_json or {}).get(
            "render_source_fingerprint"
        ):
            return False
    except OSError:
        return False
    return (clip_row.scores_json or {}).get("render_settings_fingerprint") == settings_dict


def _run_render(job_id: str, ctx: _Context) -> None:
    job, project = _get_job(job_id)
    if job is None or project is None:
        raise AppError("Project for this job no longer exists.", code="PROJECT_MISSING")

    payload = job.payload_json or {}
    clip_ids: list[str] = list(payload.get("clip_ids") or [])
    if not clip_ids:
        raise AppError("No clips were selected for rendering.", code="NO_CLIPS_SELECTED")

    with session_scope() as db:
        project_row = db.get(Project, project.id)
        if project_row is not None:
            project_row.status = "RENDERING"
        clips = db.execute(select(Clip).where(Clip.id.in_(clip_ids), Clip.project_id == project.id)).scalars().all()
        clip_snapshots = [
            {
                "id": c.id,
                "start": c.start,
                "end": c.end,
                "title": c.title,
                "transcript": c.transcript or "",
                "mood_json": dict(c.mood_json or {}),
                "render_settings": dict(c.render_settings_json or {}),
                "status": c.status,
            }
            for c in clips
        ]
        transcript = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
        segments = list(transcript.segments_json or []) if transcript else []
        source_width = project.width or 1920
        source_height = project.height or 1080
        source_fps = float(project.fps or 0)
        has_audio = bool(project.has_audio)
        facecam_state = dict(project.facecam_json or {})

    if not clip_snapshots:
        raise AppError("Selected clips no longer exist.", code="CLIPS_MISSING")
    if not segments and project.source_type != "live":
        raise AppError(
            "Transcript is missing; cannot build captions.",
            hint="Run analysis again to regenerate the transcript.",
            code="TRANSCRIPT_MISSING",
        )

    source_path = Path(project.source_path or "")
    if not source_path.exists():
        raise AppError("Source video is missing.", code="SOURCE_MISSING")

    override = payload.get("render_settings") or {}
    music_path = _resolve_music(payload.get("music_track"))
    # Do not invent frames: keep the source rate when it is below the output
    # cap, and only cap high-frame-rate sources at RENDER_FPS.
    render_fps = settings.render_fps
    if 15 <= source_fps <= settings.render_fps:
        render_fps = max(15, int(round(source_fps)))
    total = len(clip_snapshots)
    rendered = 0
    failures: list[str] = []

    _update_job(job_id, status="RENDERING", stage="RENDERING", progress=0.0, message=f"Rendering {total} clip(s)")
    ctx.info("Starting render batch", clips=total)

    for index, snapshot in enumerate(clip_snapshots):
        ctx.checkpoint()
        clip_id = snapshot["id"]
        settings_dict = {**snapshot.get("render_settings", {}), **override}
        canvas_width, canvas_height = resolve_output_size(
            settings_dict.get("aspect_ratio"), settings_dict.get("output_resolution")
        )
        facecam_plan = resolve_render_plan(
            settings_dict,
            facecam_state,
            source_width=int(source_width),
            source_height=int(source_height),
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        clip_dir = settings.clips_dir / clip_id
        clip_dir.mkdir(parents=True, exist_ok=True)
        output_path = clip_dir / "clip.mp4"
        thumb_path = settings.thumbnails_dir / f"{clip_id}.jpg"

        with session_scope() as db:
            clip_row = db.get(Clip, clip_id)
            reusable = clip_row is not None and _render_is_current(
                clip_row,
                output_path=output_path,
                source_path=source_path,
                settings_dict=settings_dict,
            )
            if clip_row is not None and not reusable:
                clip_row.status = "RENDERING"
                clip_row.render_error = None
        if reusable:
            ctx.info("Reusing verified render", clip=clip_id, title=snapshot["title"])
            rendered += 1
            _update_job(
                job_id,
                progress=round(((index + 1) / total) * 100, 1),
                message=f"Reused {index + 1}/{total} existing render(s)",
            )
            continue

        ctx.info(f"Rendering clip {index + 1}/{total}", clip=clip_id, title=snapshot["title"])
        # Upload metadata starts here, in its own thread, so it overlaps with
        # FFmpeg instead of waiting for the render batch to finish. It never
        # blocks or fails the render.
        metadata_state = get_metadata_service().start_for_clip(clip_id)
        if metadata_state == "started":
            ctx.info("Upload metadata generation started", clip=clip_id)
        try:
            check_disk_space(600 * 1024 * 1024)
            mood = resolve_mood_for_render(
                snapshot.get("mood_json"),
                snapshot.get("transcript") or "",
                settings_dict,
            )
            result = render_clip(
                source_path=source_path,
                output_path=output_path,
                thumbnail_path=thumb_path,
                start=float(snapshot["start"]),
                end=float(snapshot["end"]),
                segments=segments,
                source_width=int(source_width),
                source_height=int(source_height),
                has_audio=has_audio,
                render_settings=settings_dict,
                music_path=music_path,
                fps=render_fps,
                mood=mood,
                log=ctx,
                facecam_plan=facecam_plan,
            )
            with session_scope() as db:
                clip_row = db.get(Clip, clip_id)
                if clip_row is not None:
                    clip_row.output_path = str(result.output_path)
                    clip_row.thumbnail_path = str(result.thumbnail_path) if result.thumbnail_path else None
                    clip_row.file_size = result.file_size
                    clip_row.out_width = result.width
                    clip_row.out_height = result.height
                    clip_row.render_ms = result.render_ms
                    clip_row.render_command = " ".join(result.command)
                    clip_row.render_error = None
                    clip_row.rendered_at = utcnow()
                    clip_row.status = "COMPLETED"
                    clip_row.render_settings_json = settings_dict
                    scores = dict(clip_row.scores_json or {})
                    scores["reframe"] = result.reframe
                    scores["scene"] = result.scene
                    if result.facecam:
                        scores["facecam"] = result.facecam
                    scores["render_source_fingerprint"] = _source_fingerprint(source_path)
                    scores["render_settings_fingerprint"] = settings_dict
                    clip_row.scores_json = scores
                    clip_row.warnings_json = list(dict.fromkeys([*(clip_row.warnings_json or []), *result.warnings]))
            rendered += 1
            ctx.info("Clip rendered and verified", clip=clip_id, size=result.file_size, ms=result.render_ms)
        except JobCancelled:
            raise
        except AppError as exc:
            failures.append(f"{snapshot['title']}: {exc.message}")
            ctx.error("Clip render failed", clip=clip_id, code=exc.code, detail=exc.detail)
            with session_scope() as db:
                clip_row = db.get(Clip, clip_id)
                if clip_row is not None:
                    clip_row.status = "FAILED"
                    clip_row.render_error = f"{exc.message} {exc.hint or ''}".strip()[:2000]
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Unexpected render failure for %s", clip_id)
            failures.append(f"{snapshot['title']}: {exc}")
            with session_scope() as db:
                clip_row = db.get(Clip, clip_id)
                if clip_row is not None:
                    clip_row.status = "FAILED"
                    clip_row.render_error = str(exc)[:2000]

        _update_job(
            job_id,
            progress=round(((index + 1) / total) * 100, 1),
            message=f"Rendered {index + 1}/{total} clip(s)",
        )

    with session_scope() as db:
        project_row = db.get(Project, project.id)
        if project_row is not None:
            project_row.status = "READY" if rendered else "FAILED"
            if not rendered:
                project_row.error = "All clip renders failed."

    if rendered == 0:
        _update_job(
            job_id,
            status="FAILED",
            stage="FAILED",
            progress=100.0,
            message="No clips could be rendered",
            error="; ".join(failures)[:2000] or "Render failed",
            error_code="RENDER_FAILED",
            hint="Check the render log and try a different caption preset or reframe mode.",
            finished_at=utcnow(),
        )
        return

    message = f"Rendered {rendered}/{total} clip(s)"
    if failures:
        message += f" — {len(failures)} failed"
    _update_job(
        job_id,
        status="COMPLETED",
        stage="COMPLETED",
        progress=100.0,
        message=message,
        error="; ".join(failures)[:2000] if failures else None,
        finished_at=utcnow(),
    )
    ctx.info("Render batch complete", rendered=rendered, failed=len(failures))


def _resolve_music(track: str | None) -> Path | None:
    if not track:
        return None
    candidate = (settings.music_dir / Path(track).name).resolve()
    try:
        candidate.relative_to(settings.music_dir.resolve())
    except ValueError:
        return None
    return candidate if candidate.exists() else None
