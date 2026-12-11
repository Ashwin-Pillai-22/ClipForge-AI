"""Publishing endpoints and the signed media file Instagram downloads."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.files import stream_file
from app.config import settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.security import ensure_within_storage
from app.db.models import Clip, PublishJob
from app.schemas.publishing import (
    PublishDefaultsOut,
    PublishJobOut,
    PublishListOut,
    PublishRequest,
    PublishResponse,
)
from app.services.publishing import media as publish_media
from app.services.publishing import service

logger = get_logger("api.publishing")

router = APIRouter(prefix="/api", tags=["publishing"])

VALID_PLATFORMS = {"youtube", "instagram"}
VALID_STATUSES = {"QUEUED", "UPLOADING", "PROCESSING", "PUBLISHED", "FAILED", "CANCELLED"}
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _get_clip(db: Session, clip_id: str) -> Clip:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Clip not found.", code="CLIP_NOT_FOUND")
    return clip


def _get_job(db: Session, job_id: str) -> PublishJob:
    job = db.get(PublishJob, job_id)
    if job is None:
        raise NotFoundError("Publishing job not found.", code="PUBLISH_JOB_NOT_FOUND")
    return job


@router.get("/clips/{clip_id}/publish", response_model=PublishDefaultsOut)
def publish_defaults(clip_id: str, db: Session = Depends(get_db)) -> PublishDefaultsOut:
    clip = _get_clip(db, clip_id)
    return service.build_defaults(db, clip)


@router.get("/clips/{clip_id}/publish/thumbnail")
def get_publish_thumbnail(clip_id: str, request: Request, db: Session = Depends(get_db)):
    """Serve the custom YouTube thumbnail, falling back to the clip thumbnail."""
    clip = _get_clip(db, clip_id)
    custom = publish_media.custom_thumbnail_path(clip.id)
    if custom is not None:
        response = stream_file(request, custom, filename=custom.name, inline=True)
    elif clip.thumbnail_path:
        fallback = Path(clip.thumbnail_path)
        ensure_within_storage(fallback)
        response = stream_file(request, fallback, filename=f"{clip.id}.jpg", inline=True)
    else:
        raise NotFoundError("This clip has no thumbnail.", code="THUMBNAIL_NOT_FOUND")
    response.headers["Cache-Control"] = "private, max-age=60"
    return response


@router.post("/clips/{clip_id}/publish/thumbnail")
async def upload_publish_thumbnail(
    clip_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Store a user-chosen YouTube thumbnail (JPEG or PNG, max 2 MB)."""
    clip = _get_clip(db, clip_id)
    data = await file.read(MAX_THUMBNAIL_BYTES + 1)
    if not data:
        raise ValidationError("The thumbnail file is empty.", code="THUMBNAIL_EMPTY")
    if len(data) > MAX_THUMBNAIL_BYTES:
        raise ValidationError(
            "YouTube thumbnails must be 2 MB or smaller.",
            hint="Compress the image and try again.",
            code="THUMBNAIL_TOO_LARGE",
        )
    if data.startswith(JPEG_MAGIC):
        extension = ".jpg"
    elif data.startswith(PNG_MAGIC):
        extension = ".png"
    else:
        raise ValidationError(
            "Use a JPEG or PNG image for the thumbnail.",
            code="THUMBNAIL_FORMAT",
        )

    for existing in publish_media.THUMBNAIL_EXTENSIONS:
        (settings.publish_thumbnails_dir / f"{clip.id}{existing}").unlink(missing_ok=True)
    target = settings.publish_thumbnails_dir / f"{clip.id}{extension}"
    target.write_bytes(data)
    logger.info("Stored custom thumbnail for clip %s (%s bytes)", clip.id, len(data))
    return {
        "thumbnail_url": f"/api/clips/{clip.id}/publish/thumbnail?v={int(target.stat().st_mtime)}",
        "message": "Custom thumbnail saved. YouTube applies it after the upload finishes.",
    }


@router.delete("/clips/{clip_id}/publish/thumbnail")
def delete_publish_thumbnail(clip_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    clip = _get_clip(db, clip_id)
    removed = False
    for existing in publish_media.THUMBNAIL_EXTENSIONS:
        target = settings.publish_thumbnails_dir / f"{clip.id}{existing}"
        if target.exists():
            target.unlink(missing_ok=True)
            removed = True
    return {
        "message": "Custom thumbnail removed." if removed else "No custom thumbnail was set."
    }


@router.post("/clips/{clip_id}/publish", response_model=PublishResponse)
def publish(
    clip_id: str, payload: PublishRequest, db: Session = Depends(get_db)
) -> PublishResponse:
    clip = _get_clip(db, clip_id)
    jobs = service.enqueue_publish(db, clip, payload)
    already = [job for job in jobs if job.status == "PUBLISHED"]
    message = (
        "This render is already published to the selected platform."
        if already and len(already) == len(jobs)
        else "Publishing started."
    )
    return PublishResponse(
        items=[service.serialize_job(db, job) for job in jobs],
        message=message,
    )


@router.get("/publish/jobs", response_model=PublishListOut)
def list_jobs(
    db: Session = Depends(get_db),
    clip_id: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    platform: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PublishListOut:
    if platform and platform not in VALID_PLATFORMS:
        raise ValidationError(f"Unknown platform: {platform}", code="UNKNOWN_PLATFORM")
    if status and status not in VALID_STATUSES:
        raise ValidationError(f"Unknown publishing status: {status}", code="UNKNOWN_STATUS")

    filters = []
    if clip_id:
        filters.append(PublishJob.clip_id == clip_id)
    if platform:
        filters.append(PublishJob.platform == platform)
    if status:
        filters.append(PublishJob.status == status)

    query = select(PublishJob)
    count_query = select(func.count(PublishJob.id))
    if project_id:
        query = query.join(Clip, PublishJob.clip_id == Clip.id)
        count_query = count_query.join(Clip, PublishJob.clip_id == Clip.id)
        filters.append(Clip.project_id == project_id)
    if filters:
        query = query.where(*filters)
        count_query = count_query.where(*filters)

    total = int(db.execute(count_query).scalar_one() or 0)
    rows = db.execute(
        query.order_by(PublishJob.created_at.desc()).limit(limit).offset(offset)
    ).scalars().all()
    return PublishListOut(
        items=[service.serialize_job(db, job) for job in rows],
        total=total,
    )


@router.get("/publish/jobs/{job_id}", response_model=PublishJobOut)
def get_job(job_id: str, db: Session = Depends(get_db)) -> PublishJobOut:
    return service.serialize_job(db, _get_job(db, job_id))


@router.post("/publish/jobs/{job_id}/retry", response_model=PublishJobOut)
def retry(job_id: str, db: Session = Depends(get_db)) -> PublishJobOut:
    job = service.retry_job(db, job_id)
    return service.serialize_job(db, job)


@router.post("/publish/jobs/{job_id}/cancel", response_model=PublishJobOut)
def cancel(job_id: str, db: Session = Depends(get_db)) -> PublishJobOut:
    job = service.cancel_job(db, job_id)
    return service.serialize_job(db, job)


@router.get("/publish/media/{token}")
def signed_media(token: str, request: Request, db: Session = Depends(get_db)):
    """Serve one rendered clip to Meta using an expiring HMAC grant."""
    payload = publish_media.verify_media_url_token(token)
    job_id = str(payload.get("job_id") or "")
    clip_id = str(payload.get("clip_id") or "")
    job = db.get(PublishJob, job_id) if job_id else None
    if job is None or job.clip_id != clip_id:
        raise NotFoundError("This media link is no longer valid.", code="MEDIA_TOKEN_INVALID")
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Clip not found.", code="CLIP_NOT_FOUND")
    path = publish_media.resolve_output_path(clip)
    response = stream_file(
        request,
        path,
        media_type="video/mp4",
        filename=f"{clip.id}.mp4",
        inline=True,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
