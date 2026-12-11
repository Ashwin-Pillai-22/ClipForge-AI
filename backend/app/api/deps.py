"""Shared API dependencies and serializers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Clip, Job, Project
from app.db.session import get_db
from app.schemas.clip import ClipOut
from app.schemas.job import JobOut
from app.schemas.metadata import (
    DEFAULT_METADATA_PLATFORM,
    MetadataResponse,
    UploadMetadata,
)
from app.schemas.project import JobSummary, ProjectOut
from app.services.media_urls import (
    clip_preview_url,
    clip_thumbnail_url,
    clip_video_url,
    project_thumbnail_url,
)

__all__ = ["get_db", "clip_to_out", "job_to_out", "project_to_out", "clip_counts", "metadata_to_out"]


def clip_counts(db: Session, project_id: str) -> dict[str, int]:
    rows = db.execute(
        select(Clip.status, func.count(Clip.id)).where(Clip.project_id == project_id).group_by(Clip.status)
    ).all()
    counts = {status: int(count) for status, count in rows}
    return {
        "total": sum(counts.values()),
        "approved": counts.get("APPROVED", 0) + counts.get("RENDERING", 0) + counts.get("COMPLETED", 0),
        "rendered": counts.get("COMPLETED", 0),
    }


def clip_to_out(db: Session, clip: Clip) -> ClipOut:
    from app.services.auto_edit import clip_edit_status

    data = ClipOut.model_validate(clip)
    data.video_url = clip_video_url(clip) if clip.output_path else None
    data.thumbnail_url = clip_thumbnail_url(clip) if clip.thumbnail_path else None
    data.preview_url = clip_preview_url(clip)
    for key, value in clip_edit_status(db, clip.id).items():
        setattr(data, key, value)
    return data


def metadata_to_out(clip: Clip, message: str = "") -> MetadataResponse:
    cached = clip.upload_metadata_json or {}
    metadata = None
    if cached:
        try:
            metadata = UploadMetadata.model_validate(cached)
        except Exception:  # a malformed row should not break clip serialization
            metadata = None
    platform = (clip.metadata_platform or DEFAULT_METADATA_PLATFORM)
    if platform not in ("youtube_shorts", "instagram_reels", "tiktok"):
        platform = DEFAULT_METADATA_PLATFORM
    return MetadataResponse(
        clip_id=clip.id,
        status=(clip.metadata_status or "NONE"),  # type: ignore[arg-type]
        error=clip.metadata_error,
        platform=platform,  # type: ignore[arg-type]
        metadata=metadata,
        message=message,
    )


def job_to_out(job: Job) -> JobOut:
    return JobOut(
        id=job.id,
        project_id=job.project_id,
        kind=job.kind,
        status=job.status,
        stage=job.stage,
        progress=job.progress,
        message=job.message,
        error=job.error,
        error_code=job.error_code,
        hint=job.hint,
        logs=list(job.logs_json or [])[-120:],
        payload_json=dict(job.payload_json or {}),
        attempts=job.attempts,
        cancel_requested=job.cancel_requested,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def project_to_out(project: Project, db: Session) -> ProjectOut:
    counts = clip_counts(db, project.id)
    latest_job = db.execute(
        select(Job).where(Job.project_id == project.id).order_by(Job.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    data = ProjectOut.model_validate(project)
    data.clip_count = counts["total"]
    data.approved_count = counts["approved"]
    data.rendered_count = counts["rendered"]
    data.latest_job = JobSummary.model_validate(latest_job) if latest_job else None
    data.thumbnail_url = project_thumbnail_url(project) if project.thumbnail_path else None
    return data


def source_path_or_404(project: Project) -> Path:
    from app.core.exceptions import NotFoundError

    if not project.source_path:
        raise NotFoundError("This project has no source video yet.", code="SOURCE_NOT_UPLOADED")
    path = Path(project.source_path)
    if not path.exists():
        raise NotFoundError("Source video file is missing from storage.", code="SOURCE_MISSING")
    return path
