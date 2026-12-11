"""Clip review, editing and single-clip rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import clip_to_out, get_db, job_to_out, metadata_to_out
from app.api.files import stream_file
from app.config import settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.db.models import Clip, Job, LiveClip, Project, Transcript, utcnow
from app.schemas.clip import ClipOut, ClipRenderRequest, ClipStatusResponse, ClipUpdate
from app.schemas.job import JobCreateResponse
from app.schemas.metadata import (
    MetadataGenerateRequest,
    MetadataResponse,
    MetadataUpdate,
    UploadMetadata,
)
from app.schemas.mood import MoodDetectRequest, MoodResult
from app.services.decision_log import recent_decision_events, record_decision_event
from app.services.export_manager import build_preview
from app.services.llm.factory import get_provider
from app.services.metadata_generator import get_metadata_service, parse_metadata
from app.services.mood_detector import detect_mood, manual_mood, mood_is_fresh
from app.workers.runtime import get_queue

logger = get_logger("api.clips")

router = APIRouter(prefix="/api/clips", tags=["clips"])

MIN_CLIP_DURATION = 2.0


def _get_clip(db: Session, clip_id: str) -> Clip:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Clip not found.", code="CLIP_NOT_FOUND")
    return clip


def _invalidate_render(clip: Clip) -> None:
    if clip.output_path:
        try:
            Path(clip.output_path).unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover - best effort
            logger.warning("Could not remove stale render %s: %s", clip.output_path, exc)
    clip.output_path = None
    clip.file_size = None
    clip.out_width = None
    clip.out_height = None
    clip.render_ms = None
    clip.render_command = None
    clip.render_error = None
    clip.rendered_at = None
    if clip.status == "COMPLETED":
        clip.status = "APPROVED"


@router.get("/decisions")
def list_decision_events(limit: int = Query(default=100, ge=1, le=1000)) -> dict[str, Any]:
    """Inspect the append-only decision log used for feedback and future ML."""

    return {"items": recent_decision_events(limit)}


@router.get("/{clip_id}", response_model=ClipOut)
def get_clip(clip_id: str, db: Session = Depends(get_db)) -> ClipOut:
    return clip_to_out(db, _get_clip(db, clip_id))


@router.patch("/{clip_id}", response_model=ClipStatusResponse)
def update_clip(clip_id: str, payload: ClipUpdate, db: Session = Depends(get_db)) -> ClipStatusResponse:
    clip = _get_clip(db, clip_id)
    if clip.status == "RENDERING":
        raise ConflictError(
            "This clip is currently rendering.",
            hint="Wait for the render to finish before editing it.",
            code="CLIP_RENDERING",
        )

    project = db.get(Project, clip.project_id)
    fields = payload.model_dump(exclude_unset=True)
    timing_changed = "start" in fields or "end" in fields
    before_timing = (
        {"start": round(clip.start, 3), "end": round(clip.end, 3), "duration": round(clip.duration, 3)}
        if timing_changed
        else None
    )

    if timing_changed:
        start = float(fields.get("start", clip.start))
        end = float(fields.get("end", clip.end))
        if end <= start:
            raise ValidationError("Clip end must be after its start.", code="INVALID_CLIP_RANGE")
        if end - start < MIN_CLIP_DURATION:
            raise ValidationError(
                f"Clips must be at least {MIN_CLIP_DURATION:.0f} seconds long.",
                code="CLIP_TOO_SHORT",
            )
        max_duration = float(project.duration) if project and project.duration else None
        if max_duration and end > max_duration + 0.25:
            raise ValidationError(
                "Clip end is beyond the end of the source video.",
                detail={"source_duration": max_duration, "requested_end": end},
                code="CLIP_OUT_OF_RANGE",
            )
        clip.start = round(start, 3)
        clip.end = round(end, 3)
        clip.duration = round(clip.end - clip.start, 3)
        _invalidate_render(clip)

    for key in ("title", "hook", "description", "category", "transcript"):
        if key in fields and fields[key] is not None:
            setattr(clip, key, fields[key])

    if "render_settings" in fields and fields["render_settings"] is not None:
        clip.render_settings_json = dict(fields["render_settings"])
        if clip.status == "COMPLETED":
            clip.status = "APPROVED"

    db.commit()
    db.refresh(clip)
    if before_timing is not None:
        record_decision_event(
            event_type="timing_adjusted",
            decision="edited",
            project_id=clip.project_id,
            clip_id=clip.id,
            source="user",
            before=before_timing,
            after={
                "start": round(clip.start, 3),
                "end": round(clip.end, 3),
                "duration": round(clip.duration, 3),
            },
        )
    return ClipStatusResponse(clip=clip_to_out(db, clip), message="Clip updated")


@router.get("/{clip_id}/metadata", response_model=MetadataResponse)
def get_clip_metadata(clip_id: str, db: Session = Depends(get_db)) -> MetadataResponse:
    return metadata_to_out(_get_clip(db, clip_id))


@router.patch("/{clip_id}/metadata", response_model=MetadataResponse)
def update_clip_metadata(
    clip_id: str,
    payload: MetadataUpdate,
    db: Session = Depends(get_db),
) -> MetadataResponse:
    """Persist user edits to generated metadata without calling the model."""
    clip = _get_clip(db, clip_id)
    cached = parse_metadata(dict(clip.upload_metadata_json or {}))
    if cached is None:
        raise ConflictError(
            "Upload metadata has not been generated for this clip yet.",
            hint="Generate metadata first, then edit it.",
            code="METADATA_NOT_READY",
        )

    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    merged = {**cached.model_dump(mode="json"), **updates}
    try:
        updated = UploadMetadata.model_validate(merged)
    except PydanticValidationError as exc:
        raise ValidationError(
            "The metadata edit could not be validated.",
            detail=str(exc)[:1200],
            code="INVALID_METADATA",
        ) from exc

    clip.upload_metadata_json = updated.model_dump(mode="json")
    clip.metadata_updated_at = utcnow()
    db.commit()
    db.refresh(clip)
    return metadata_to_out(clip, "Metadata saved")


@router.post(
    "/{clip_id}/metadata/generate",
    response_model=MetadataResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def generate_clip_metadata(
    clip_id: str,
    payload: MetadataGenerateRequest,
    db: Session = Depends(get_db),
) -> MetadataResponse:
    """Start metadata generation outside the render queue.

    The rendered MP4 is untouched. A failure only flips ``metadata_status`` to
    ``FAILED`` so the UI can offer a retry.
    """
    clip = _get_clip(db, clip_id)
    if not (clip.transcript or "").strip():
        raise ConflictError(
            "This clip has no transcript, so upload metadata cannot be generated.",
            hint="Run analysis again to regenerate the transcript.",
            code="TRANSCRIPT_MISSING",
        )

    state = get_metadata_service().start_for_clip(
        clip.id,
        force=payload.force,
        platform=payload.platform,
    )
    if state == "running":
        raise ConflictError(
            "Upload metadata is already being generated.",
            hint="Wait for the current generation to finish.",
            code="METADATA_GENERATING",
        )

    db.expire_all()
    clip = _get_clip(db, clip_id)
    message = "Upload metadata is already up to date" if state == "cached" else "Upload metadata generation started"
    return metadata_to_out(clip, message)


@router.post("/{clip_id}/approve", response_model=ClipStatusResponse)
def approve_clip(clip_id: str, db: Session = Depends(get_db)) -> ClipStatusResponse:
    clip = _get_clip(db, clip_id)
    if clip.status == "RENDERING":
        raise ConflictError("This clip is currently rendering.", code="CLIP_RENDERING")
    clip.status = "APPROVED"
    clip.render_error = None
    db.commit()
    db.refresh(clip)
    record_decision_event(
        event_type="approved",
        decision="approved",
        source="user",
        project_id=clip.project_id,
        clip_id=clip.id,
        after={"status": clip.status, "composite_score": clip.composite_score},
    )
    return ClipStatusResponse(clip=clip_to_out(db, clip), message="Clip approved")


@router.post("/{clip_id}/reject", response_model=ClipStatusResponse)
def reject_clip(clip_id: str, db: Session = Depends(get_db)) -> ClipStatusResponse:
    clip = _get_clip(db, clip_id)
    if clip.status == "RENDERING":
        raise ConflictError("This clip is currently rendering.", code="CLIP_RENDERING")
    clip.status = "REJECTED"
    db.commit()
    db.refresh(clip)
    record_decision_event(
        event_type="rejected",
        decision="rejected",
        source="user",
        project_id=clip.project_id,
        clip_id=clip.id,
        after={"status": clip.status, "composite_score": clip.composite_score},
    )
    return ClipStatusResponse(clip=clip_to_out(db, clip), message="Clip rejected")


@router.post("/{clip_id}/mood", response_model=ClipStatusResponse)
def detect_clip_mood(
    clip_id: str,
    payload: MoodDetectRequest,
    db: Session = Depends(get_db),
) -> ClipStatusResponse:
    """Detect, re-detect or manually override the caption mood for one clip."""
    clip = _get_clip(db, clip_id)
    if clip.status == "RENDERING":
        raise ConflictError("This clip is currently rendering.", code="CLIP_RENDERING")
    if not (clip.transcript or "").strip():
        raise ConflictError(
            "This clip has no transcript, so its mood cannot be analysed.",
            hint="Run analysis again to regenerate the transcript.",
            code="TRANSCRIPT_MISSING",
        )

    if payload.mood:
        result: MoodResult = manual_mood(payload.mood)
    elif payload.force or not mood_is_fresh(clip.mood_json, clip.transcript or ""):
        result = detect_mood(clip.transcript or "", provider=get_provider(), title=clip.title)
    else:
        result = MoodResult.model_validate(clip.mood_json)

    clip.mood_json = result.model_dump()
    db.commit()
    db.refresh(clip)
    return ClipStatusResponse(clip=clip_to_out(db, clip), message=f"Mood set to {result.mood}")


@router.post("/{clip_id}/render", response_model=JobCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def render_clip(clip_id: str, payload: ClipRenderRequest, db: Session = Depends(get_db)) -> JobCreateResponse:
    clip = _get_clip(db, clip_id)
    if clip.status == "RENDERING":
        raise ConflictError("This clip is already rendering.", code="CLIP_RENDERING")

    project = db.get(Project, clip.project_id)
    if project is None:
        raise NotFoundError("The project for this clip no longer exists.", code="PROJECT_NOT_FOUND")
    if not project.source_path or not Path(project.source_path).exists():
        raise NotFoundError("The source video is missing.", code="SOURCE_MISSING")

    busy = db.execute(
        select(Job)
        .where(
            Job.project_id == project.id,
            Job.status.in_(("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")),
        )
        .limit(1)
    ).scalar_one_or_none()
    if busy is not None:
        raise ConflictError(
            "Another job is already running for this project.",
            hint="Wait for it to finish, then render this clip.",
            code="PROJECT_BUSY",
        )

    transcript = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
    # Live captures can be genuinely silent (video-only stream). Those clips
    # have no transcript, but they are still valid edits: render them without
    # captions instead of leaving the Render button permanently broken.
    if (transcript is None or not transcript.segments_json) and project.source_type != "live":
        raise ConflictError(
            "This project has no transcript, so captions cannot be generated.",
            hint="Run analysis first.",
            code="TRANSCRIPT_MISSING",
        )

    render_settings = payload.render_settings.model_dump() if payload.render_settings else dict(clip.render_settings_json or {})
    clip.status = "APPROVED"
    clip.render_error = None

    render_priority = 0.0
    if project.source_type == "live":
        live_clip = db.execute(
            select(LiveClip).where(LiveClip.clip_id == clip.id)
        ).scalar_one_or_none()
        if live_clip is not None:
            render_priority = round(float(live_clip.viral_score), 1)

    job = Job(
        project_id=project.id,
        kind="render",
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Queued clip render",
        payload_json={
            "clip_ids": [clip.id],
            "render_settings": render_settings,
            "music_track": render_settings.get("music_track"),
            "priority": render_priority,
        },
    )
    db.add(job)
    project.status = "QUEUED"
    project.error = None
    db.commit()
    db.refresh(job)
    get_queue().notify()
    return JobCreateResponse(job=job_to_out(job), message="Clip render queued")


@router.get("/{clip_id}/preview")
def clip_preview(clip_id: str, request: Request, db: Session = Depends(get_db)):
    clip = _get_clip(db, clip_id)
    project = db.get(Project, clip.project_id)
    if project is None or not project.source_path:
        raise NotFoundError("The source video is missing.", code="SOURCE_MISSING")
    source = Path(project.source_path)
    if not source.exists():
        raise NotFoundError("The source video file is missing from storage.", code="SOURCE_MISSING")

    output = settings.clips_dir / clip.id / "preview.mp4"
    try:
        build_preview(source, output, clip.start, clip.end, clip.id)
    except ValueError as exc:
        raise AppError(
            "Could not generate a preview for this clip.",
            detail=str(exc)[:1200],
            hint="Check that FFmpeg is installed and that the source file is readable.",
            code="PREVIEW_FAILED",
            status_code=500,
        ) from exc
    return stream_file(request, output, media_type="video/mp4", inline=True)


@router.get("/{clip_id}/video")
def clip_video(clip_id: str, request: Request, db: Session = Depends(get_db)):
    clip = _get_clip(db, clip_id)
    if not clip.output_path:
        raise NotFoundError(
            "This clip has not been rendered yet.",
            hint="Approve the clip and render it.",
            code="CLIP_NOT_RENDERED",
        )
    path = Path(clip.output_path)
    if not path.exists():
        raise NotFoundError(
            "The rendered file is missing from storage.",
            hint="Render the clip again.",
            code="RENDER_FILE_MISSING",
        )
    record_decision_event(
        event_type="downloaded",
        decision="keep",
        source="user",
        project_id=clip.project_id,
        clip_id=clip.id,
        after={"status": clip.status, "composite_score": clip.composite_score},
    )
    return stream_file(request, path, media_type="video/mp4", inline=True)


@router.get("/{clip_id}/thumbnail")
def clip_thumbnail(clip_id: str, request: Request, db: Session = Depends(get_db)):
    clip = _get_clip(db, clip_id)
    project = db.get(Project, clip.project_id)
    candidates = [
        Path(clip.thumbnail_path) if clip.thumbnail_path else None,
        Path(project.thumbnail_path) if project and project.thumbnail_path else None,
        settings.thumbnails_dir / f"{clip.id}.jpg",
        settings.thumbnails_dir / f"{clip.project_id}.jpg",
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return stream_file(request, candidate, media_type="image/jpeg", inline=True)
    raise NotFoundError("No thumbnail is available for this clip.", code="THUMBNAIL_NOT_FOUND")


@router.get("/{clip_id}/captions")
def clip_captions(clip_id: str, db: Session = Depends(get_db)):
    clip = _get_clip(db, clip_id)
    path = settings.clips_dir / clip.id / "captions.ass"
    if not path.exists():
        raise NotFoundError(
            "Captions have not been generated for this clip yet.",
            hint="Render the clip first.",
            code="CAPTIONS_NOT_FOUND",
        )
    return stream_file_text(path, filename=f"{clip.id}.ass")


def stream_file_text(path: Path, filename: str):
    from fastapi.responses import FileResponse

    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=filename)
