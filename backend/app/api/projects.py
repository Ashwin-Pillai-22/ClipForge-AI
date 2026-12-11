"""Project lifecycle, uploads, URL ingestion and analysis kick-off."""

from __future__ import annotations

import shutil
from pathlib import Path

import aiofiles
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import clip_counts, clip_to_out, get_db, job_to_out, project_to_out, source_path_or_404
from app.api.files import stream_file
from app.config import settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.security import safe_extension, validate_source_url, validate_upload_filename
from app.db.models import Clip, Job, Project, Transcript
from app.schemas.clip import (
    ClipListOut,
    RenderApprovedRequest,
    TranscriptOut,
)
from app.schemas.job import JobCreateResponse
from app.schemas.project import (
    ProjectCreate,
    ProjectListOut,
    ProjectOut,
    ProjectUpdate,
    SourceUrlRequest,
    StatsOut,
)
from app.services.video_analyzer import MediaInfo, generate_source_thumbnail, probe_media
from app.services.youtube import download_url
from app.workers.runtime import get_queue

logger = get_logger("api.projects")

router = APIRouter(prefix="/api/projects", tags=["projects"])
stats_router = APIRouter(prefix="/api", tags=["stats"])

ACTIVE_JOB_STATES = ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")
UPLOAD_CHUNK = 1024 * 1024


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise NotFoundError("Project not found.", code="PROJECT_NOT_FOUND")
    return project


def _active_job(db: Session, project_id: str) -> Job | None:
    return db.execute(
        select(Job)
        .where(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATES))
        .order_by(Job.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _ensure_not_busy(db: Session, project: Project) -> None:
    job = _active_job(db, project.id)
    if job is not None:
        raise ConflictError(
            f"A {job.kind} job is already {job.status.lower()} for this project.",
            hint="Wait for it to finish or cancel it from the Processing page.",
            code="PROJECT_BUSY",
        )


def _apply_media(project: Project, path: Path, info: MediaInfo, filename: str | None, source_type: str) -> None:
    project.source_path = str(path)
    project.source_type = source_type
    project.original_filename = filename
    project.duration = info.duration
    project.width = info.width
    project.height = info.height
    project.fps = info.fps
    project.video_codec = info.video_codec
    project.audio_codec = info.audio_codec
    project.audio_channels = info.audio_channels
    project.sample_rate = info.sample_rate
    project.has_audio = info.has_audio
    project.size_bytes = info.size_bytes
    project.status = "UPLOADED"
    project.error = None

    thumbnail = settings.thumbnails_dir / f"{project.id}.jpg"
    generated = generate_source_thumbnail(path, thumbnail)
    project.thumbnail_path = str(generated) if generated else None


def _remove_previous_source(project: Project, new_path: Path) -> None:
    if not project.source_path:
        return
    previous = Path(project.source_path)
    try:
        if previous.resolve() == new_path.resolve():
            return
        if previous.is_file():
            previous.unlink(missing_ok=True)
    except OSError as exc:  # pragma: no cover - best effort cleanup
        logger.warning("Could not remove previous source %s: %s", previous, exc)


def _queue_job(db: Session, project: Project, job: Job, message: str) -> JobCreateResponse:
    db.add(job)
    project.status = "QUEUED"
    project.error = None
    db.commit()
    db.refresh(job)
    get_queue().notify()
    logger.info("Queued %s job %s for project %s", job.kind, job.id, project.id)
    return JobCreateResponse(job=job_to_out(job), message=message)


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@router.get("", response_model=ProjectListOut)
def list_projects(
    db: Session = Depends(get_db),
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ProjectListOut:
    query = select(Project).where(Project.source_type != "live")
    count_query = select(func.count(Project.id)).where(Project.source_type != "live")
    if status_filter:
        query = query.where(Project.status == status_filter.upper())
        count_query = count_query.where(Project.status == status_filter.upper())
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(Project.title.ilike(pattern))
        count_query = count_query.where(Project.title.ilike(pattern))

    total = int(db.scalar(count_query) or 0)
    rows = db.execute(query.order_by(Project.created_at.desc()).limit(limit).offset(offset)).scalars().all()
    return ProjectListOut(items=[project_to_out(project, db) for project in rows], total=total)


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> ProjectOut:
    project = Project(
        title=payload.title.strip(),
        source_type=payload.source_type,
        source_url=payload.source_url,
        settings_json=payload.settings.model_dump(),
        status="DRAFT",
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project_to_out(project, db)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db)) -> ProjectOut:
    return project_to_out(_get_project(db, project_id), db)


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, payload: ProjectUpdate, db: Session = Depends(get_db)) -> ProjectOut:
    project = _get_project(db, project_id)
    if payload.title is not None:
        project.title = payload.title.strip()
    if payload.settings is not None:
        project.settings_json = payload.settings.model_dump()
    db.commit()
    db.refresh(project)
    return project_to_out(project, db)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: str, db: Session = Depends(get_db)) -> None:
    from app.services.export_manager import remove_project_files

    project = _get_project(db, project_id)
    _ensure_not_busy(db, project)

    clips = db.execute(select(Clip).where(Clip.project_id == project.id)).scalars().all()
    owned_paths: list[str] = [project.source_path] if project.source_path else []
    for clip in clips:
        if clip.output_path:
            owned_paths.append(clip.output_path)
        if clip.thumbnail_path:
            owned_paths.append(clip.thumbnail_path)
        owned_paths.append(str(settings.clips_dir / clip.id))
        owned_paths.extend(
            str(settings.publish_thumbnails_dir / f"{clip.id}{extension}")
            for extension in (".jpg", ".jpeg", ".png")
        )
    if project.thumbnail_path:
        owned_paths.append(project.thumbnail_path)
    owned_paths.extend(
        [
            str(settings.audio_dir / f"{project.id}.wav"),
            str(settings.transcripts_dir / f"{project.id}.json"),
        ]
    )

    db.delete(project)
    db.commit()
    remove_project_files(project.id, None, owned_paths)
    logger.info("Deleted project %s", project_id)


# ---------------------------------------------------------------------------
# Source ingestion
# ---------------------------------------------------------------------------


@router.post("/{project_id}/upload", response_model=ProjectOut)
async def upload_source(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> ProjectOut:
    project = _get_project(db, project_id)
    _ensure_not_busy(db, project)

    filename = validate_upload_filename(file.filename or "upload.mp4")
    extension = safe_extension(filename)
    destination = settings.uploads_dir / f"{project.id}{extension}"
    temp_path = settings.uploads_dir / f"{project.id}{extension}.part"
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes:
        raise ValidationError(
            f"File exceeds the {settings.max_upload_mb} MB limit.",
            hint="Raise MAX_UPLOAD_MB in backend/.env or compress the video.",
            code="FILE_TOO_LARGE",
        )

    written = 0
    try:
        async with aiofiles.open(temp_path, "wb") as handle:
            while True:
                chunk = await file.read(UPLOAD_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > settings.max_upload_bytes:
                    raise ValidationError(
                        f"File exceeds the {settings.max_upload_mb} MB limit.",
                        hint="Raise MAX_UPLOAD_MB in backend/.env or compress the video.",
                        code="FILE_TOO_LARGE",
                    )
                await handle.write(chunk)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    if written == 0:
        temp_path.unlink(missing_ok=True)
        raise ValidationError("The uploaded file was empty.", code="EMPTY_UPLOAD")

    try:
        info = probe_media(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    _remove_previous_source(project, destination)
    temp_path.replace(destination)
    _apply_media(project, destination, info, filename, "upload")
    project.source_url = None
    db.commit()
    db.refresh(project)
    logger.info("Uploaded source for project %s (%.1f MB)", project.id, written / 1024**2)
    return project_to_out(project, db)


@router.post("/{project_id}/source-url", response_model=ProjectOut)
def ingest_source_url(project_id: str, payload: SourceUrlRequest, db: Session = Depends(get_db)) -> ProjectOut:
    project = _get_project(db, project_id)
    _ensure_not_busy(db, project)

    url = validate_source_url(payload.url)
    path = download_url(url, settings.uploads_dir, project.id, settings.max_upload_bytes)
    info = probe_media(path)
    _apply_media(project, path, info, path.name, "url")
    project.source_url = url
    db.commit()
    db.refresh(project)
    return project_to_out(project, db)


# ---------------------------------------------------------------------------
# Analysis / rendering
# ---------------------------------------------------------------------------


@router.post("/{project_id}/analyze", response_model=JobCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def start_analysis(project_id: str, db: Session = Depends(get_db)) -> JobCreateResponse:
    project = _get_project(db, project_id)
    _ensure_not_busy(db, project)
    source_path_or_404(project)

    job = Job(
        project_id=project.id,
        kind="analyze",
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Queued for analysis",
        payload_json={},
    )
    return _queue_job(db, project, job, "Analysis queued")


@router.post("/{project_id}/render-approved", response_model=JobCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def render_approved(
    project_id: str,
    payload: RenderApprovedRequest,
    db: Session = Depends(get_db),
) -> JobCreateResponse:
    project = _get_project(db, project_id)
    _ensure_not_busy(db, project)
    source_path_or_404(project)

    transcript = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
    if transcript is None or not transcript.segments_json:
        raise ConflictError(
            "This project has no transcript yet, so captions cannot be generated.",
            hint="Run analysis first.",
            code="TRANSCRIPT_MISSING",
        )

    if payload.clip_ids:
        clips = db.execute(
            select(Clip).where(Clip.id.in_(payload.clip_ids), Clip.project_id == project.id)
        ).scalars().all()
        found = {clip.id for clip in clips}
        missing = [clip_id for clip_id in payload.clip_ids if clip_id not in found]
        if missing:
            raise NotFoundError(
                "Some selected clips no longer exist.",
                detail={"missing": missing},
                code="CLIPS_MISSING",
            )
    else:
        clips = db.execute(
            select(Clip).where(Clip.project_id == project.id, Clip.status == "APPROVED")
        ).scalars().all()

    if not clips:
        raise ValidationError(
            "No approved clips are ready to render.",
            hint="Approve at least one clip in the review studio.",
            code="NO_APPROVED_CLIPS",
        )

    if not payload.force:
        clips = [clip for clip in clips if clip.status != "COMPLETED"]
        if not clips:
            raise ValidationError(
                "All selected clips are already rendered.",
                hint="Use force=true to render them again with the current settings.",
                code="ALREADY_RENDERED",
            )

    render_settings = payload.render_settings.model_dump() if payload.render_settings else {}
    for clip in clips:
        if clip.status == "REJECTED":
            clip.status = "APPROVED"
        clip.render_error = None

    job = Job(
        project_id=project.id,
        kind="render",
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message=f"Queued render for {len(clips)} clip(s)",
        payload_json={
            "clip_ids": [clip.id for clip in clips],
            "render_settings": render_settings,
            "music_track": render_settings.get("music_track"),
        },
    )
    return _queue_job(db, project, job, f"Rendering {len(clips)} clip(s)")


# ---------------------------------------------------------------------------
# Project media / derived data
# ---------------------------------------------------------------------------


@router.get("/{project_id}/clips", response_model=ClipListOut)
def list_project_clips(
    project_id: str,
    db: Session = Depends(get_db),
    status_filter: str | None = Query(default=None, alias="status"),
) -> ClipListOut:
    project = _get_project(db, project_id)
    query = select(Clip).where(Clip.project_id == project.id)
    if status_filter:
        query = query.where(Clip.status == status_filter.upper())
    clips = db.execute(query.order_by(Clip.composite_score.desc(), Clip.start.asc())).scalars().all()
    return ClipListOut(items=[clip_to_out(db, clip) for clip in clips], total=len(clips))


@router.get("/{project_id}/transcript", response_model=TranscriptOut)
def get_transcript(project_id: str, db: Session = Depends(get_db)) -> TranscriptOut:
    project = _get_project(db, project_id)
    transcript = db.execute(select(Transcript).where(Transcript.project_id == project.id)).scalar_one_or_none()
    if transcript is None:
        raise NotFoundError(
            "No transcript exists for this project yet.",
            hint="Run analysis to transcribe the video.",
            code="TRANSCRIPT_NOT_FOUND",
        )
    words = list(transcript.words_json or [])
    return TranscriptOut(
        project_id=project.id,
        language=transcript.language,
        language_probability=transcript.language_probability,
        duration=transcript.duration,
        model=transcript.model,
        segments=list(transcript.segments_json or []),
        words=words,
        word_count=len(words),
    )


@router.get("/{project_id}/thumbnail")
def project_thumbnail(project_id: str, request: Request, db: Session = Depends(get_db)):
    project = _get_project(db, project_id)
    candidates = [
        Path(project.thumbnail_path) if project.thumbnail_path else None,
        settings.thumbnails_dir / f"{project.id}.jpg",
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return stream_file(request, candidate, media_type="image/jpeg", inline=True)
    raise NotFoundError("No thumbnail is available yet.", code="THUMBNAIL_NOT_FOUND")


@router.get("/{project_id}/source")
def stream_source(project_id: str, request: Request, db: Session = Depends(get_db)):
    project = _get_project(db, project_id)
    path = source_path_or_404(project)
    return stream_file(request, path, inline=True)


# ---------------------------------------------------------------------------
# Dashboard statistics
# ---------------------------------------------------------------------------


@stats_router.get("/stats", response_model=StatsOut)
def dashboard_stats(db: Session = Depends(get_db)) -> StatsOut:
    # Hidden live-clip projects live in their own library and must not inflate
    # the main dashboard counters.
    visible_project = Project.source_type != "live"
    project_count = int(db.scalar(select(func.count(Project.id)).where(visible_project)) or 0)
    processed = int(
        db.scalar(select(func.count(Project.id)).where(visible_project, Project.duration.is_not(None)))
        or 0
    )
    total_seconds = float(
        db.scalar(select(func.coalesce(func.sum(Project.duration), 0.0)).where(visible_project)) or 0.0
    )
    visible_clip = Clip.project_id.in_(select(Project.id).where(visible_project))
    clip_count = int(db.scalar(select(func.count(Clip.id)).where(visible_clip)) or 0)
    rendered = int(
        db.scalar(select(func.count(Clip.id)).where(visible_clip, Clip.status == "COMPLETED")) or 0
    )
    render_ms = float(
        db.scalar(select(func.coalesce(func.sum(Clip.render_ms), 0)).where(visible_clip)) or 0.0
    )
    active = int(db.scalar(select(func.count(Job.id)).where(Job.status.in_(ACTIVE_JOB_STATES))) or 0)
    return StatsOut(
        projects=project_count,
        videos_processed=processed,
        total_video_seconds=round(total_seconds, 2),
        clips_generated=clip_count,
        clips_rendered=rendered,
        render_seconds=round(render_ms / 1000, 2),
        active_jobs=active,
    )
