"""Export library, downloads, ZIP bundles and re-rendering."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, job_to_out
from app.config import settings
from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.db.models import Clip, Job, Project, Transcript
from app.schemas.clip import ClipRenderRequest, ExportListOut, ExportOut
from app.schemas.job import JobCreateResponse
from app.services.export_manager import build_bundle, export_filename
from app.services.media_urls import clip_thumbnail_url, clip_video_url
from app.workers.runtime import get_queue

logger = get_logger("api.exports")

router = APIRouter(prefix="/api/exports", tags=["exports"])

ACTIVE_STATES = ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")


def _rendered_clips(db: Session, project_id: str | None = None) -> list[tuple[Clip, Project]]:
    query = (
        select(Clip, Project)
        .join(Project, Clip.project_id == Project.id)
        .where(
            Clip.status == "COMPLETED",
            Clip.output_path.is_not(None),
        )
    )
    if project_id:
        query = query.where(Clip.project_id == project_id)
    rows = db.execute(query.order_by(Clip.rendered_at.desc(), Clip.composite_score.desc())).all()
    return [(clip, project) for clip, project in rows if clip.output_path and Path(clip.output_path).exists()]


def _to_export(db: Session, clip: Clip, project: Project) -> ExportOut:
    from app.services.auto_edit import clip_edit_status

    filename = export_filename(clip.title, clip.id)
    return ExportOut(
        clip_id=clip.id,
        project_id=project.id,
        project_title=project.title,
        title=clip.title,
        filename=filename,
        duration=clip.duration,
        width=clip.out_width,
        height=clip.out_height,
        file_size=clip.file_size,
        rendered_at=clip.rendered_at,
        video_url=clip_video_url(clip),
        thumbnail_url=clip_thumbnail_url(clip) if clip.thumbnail_path else None,
        download_url=f"/api/exports/{clip.id}/download",
        is_live=project.source_type == "live",
        **clip_edit_status(db, clip.id),
    )


@router.get("", response_model=ExportListOut)
def list_exports(
    db: Session = Depends(get_db),
    project_id: str | None = Query(default=None),
) -> ExportListOut:
    rows = _rendered_clips(db, project_id)
    items = [_to_export(db, clip, project) for clip, project in rows]
    return ExportListOut(
        items=items,
        total=len(items),
        total_bytes=sum(item.file_size or 0 for item in items),
    )


@router.get("/bundle")
def download_bundle(
    request: Request,
    db: Session = Depends(get_db),
    project_id: str | None = Query(default=None),
) -> FileResponse:
    rows = _rendered_clips(db, project_id)
    if not rows:
        raise NotFoundError(
            "There are no rendered clips to package.",
            hint="Approve and render at least one clip first.",
            code="NO_EXPORTS",
        )
    clips = [clip for clip, _project in rows]
    title = rows[0][1].title if project_id else "ClipForge library"
    slug = (project_id or "library").replace("/", "_")
    output = settings.exports_dir / f"clipforge-{slug}.zip"
    try:
        path, count = build_bundle(clips, title, output)
    except ValueError as exc:
        raise NotFoundError(str(exc), code="NO_EXPORTS") from exc
    logger.info("Serving export bundle with %d clip(s)", count)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"clipforge-{slug}.zip",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{clip_id}", response_model=ExportOut)
def get_export(clip_id: str, db: Session = Depends(get_db)) -> ExportOut:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Export not found.", code="EXPORT_NOT_FOUND")
    project = db.get(Project, clip.project_id)
    if project is None or clip.status != "COMPLETED" or not clip.output_path:
        raise NotFoundError(
            "This clip has not been rendered yet.",
            hint="Approve the clip and start a render.",
            code="CLIP_NOT_RENDERED",
        )
    if not Path(clip.output_path).exists():
        raise NotFoundError(
            "The rendered file is missing from storage.",
            hint="Render the clip again.",
            code="RENDER_FILE_MISSING",
        )
    return _to_export(db, clip, project)


@router.get("/{clip_id}/download")
def download_export(clip_id: str, db: Session = Depends(get_db)) -> FileResponse:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Export not found.", code="EXPORT_NOT_FOUND")
    if not clip.output_path or not Path(clip.output_path).exists():
        raise NotFoundError(
            "The rendered file is missing.",
            hint="Render the clip again.",
            code="RENDER_FILE_MISSING",
        )
    path = Path(clip.output_path)
    filename = export_filename(clip.title, clip.id)
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=filename,
        headers={"Cache-Control": "private, max-age=0, must-revalidate"},
    )


@router.post("/{clip_id}/regenerate", response_model=JobCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def regenerate_export(
    clip_id: str,
    payload: ClipRenderRequest,
    db: Session = Depends(get_db),
) -> JobCreateResponse:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Clip not found.", code="CLIP_NOT_FOUND")
    project = db.get(Project, clip.project_id)
    if project is None:
        raise NotFoundError("The project for this clip no longer exists.", code="PROJECT_NOT_FOUND")
    if not project.source_path or not Path(project.source_path).exists():
        raise NotFoundError("The source video is missing.", code="SOURCE_MISSING")

    busy = db.execute(
        select(Job).where(Job.project_id == project.id, Job.status.in_(ACTIVE_STATES)).limit(1)
    ).scalar_one_or_none()
    if busy is not None:
        raise ConflictError(
            "Another job is already running for this project.",
            hint="Wait for it to finish, then regenerate this clip.",
            code="PROJECT_BUSY",
        )

    transcript = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
    if transcript is None or not transcript.segments_json:
        raise ConflictError(
            "This project has no transcript, so captions cannot be generated.",
            hint="Run analysis first.",
            code="TRANSCRIPT_MISSING",
        )

    render_settings = payload.render_settings.model_dump() if payload.render_settings else dict(clip.render_settings_json or {})
    clip.status = "APPROVED"
    clip.render_error = None

    job = Job(
        project_id=project.id,
        kind="render",
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Queued clip regeneration",
        payload_json={
            "clip_ids": [clip.id],
            "render_settings": render_settings,
            "music_track": render_settings.get("music_track"),
        },
    )
    db.add(job)
    project.status = "QUEUED"
    project.error = None
    db.commit()
    db.refresh(job)
    get_queue().notify()
    return JobCreateResponse(job=job_to_out(job), message="Regeneration queued")
