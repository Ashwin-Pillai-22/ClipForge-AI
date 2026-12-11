"""Job inspection, cancellation and retry."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, job_to_out
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.db.models import Clip, Job, Project, Transcript, utcnow
from app.schemas.job import JobCreateResponse, JobListOut, JobOut
from app.workers.runtime import get_queue

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

ACTIVE_JOB_STATES = (
    "QUEUED",
    "ANALYZING",
    "TRANSCRIBING",
    "DETECTING_CLIPS",
    "RANKING_CLIPS",
    "RENDERING",
    "PAUSED",
)
TERMINAL_JOB_STATES = ("COMPLETED", "FAILED", "CANCELLED")


def _get_job(db: Session, job_id: str) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise NotFoundError("Job not found.", code="JOB_NOT_FOUND")
    return job


def _project_busy(db: Session, project_id: str) -> Job | None:
    return db.execute(
        select(Job)
        .where(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATES))
        .order_by(Job.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


@router.get("", response_model=JobListOut)
def list_jobs(
    db: Session = Depends(get_db),
    project_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> JobListOut:
    query = select(Job)
    count_query = select(func.count(Job.id))
    if project_id:
        query = query.where(Job.project_id == project_id)
        count_query = count_query.where(Job.project_id == project_id)
    if status_filter:
        normalized = status_filter.upper()
        query = query.where(Job.status == normalized)
        count_query = count_query.where(Job.status == normalized)

    total = int(db.scalar(count_query) or 0)
    rows = db.execute(query.order_by(Job.created_at.desc()).limit(limit).offset(offset)).scalars().all()
    return JobListOut(items=[job_to_out(job) for job in rows], total=total)


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str, db: Session = Depends(get_db)) -> JobOut:
    return job_to_out(_get_job(db, job_id))


@router.post("/{job_id}/retry", response_model=JobCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def retry_job(job_id: str, db: Session = Depends(get_db)) -> JobCreateResponse:
    job = _get_job(db, job_id)
    if job.status not in ("FAILED", "CANCELLED"):
        raise ConflictError(
            "Only failed or cancelled jobs can be retried.",
            hint="Wait for the current job to finish.",
            code="JOB_NOT_RETRYABLE",
        )

    project = db.get(Project, job.project_id)
    if project is None:
        raise NotFoundError("The project for this job no longer exists.", code="PROJECT_NOT_FOUND")

    busy = _project_busy(db, project.id)
    if busy is not None:
        raise ConflictError(
            "Another job is already running for this project.",
            hint="Cancel it or wait for it to finish before retrying.",
            code="PROJECT_BUSY",
        )

    payload = dict(job.payload_json or {})
    if job.kind == "render":
        clip_ids = list(payload.get("clip_ids") or [])
        if not clip_ids:
            raise ValidationError("This render job has no clips to retry.", code="NO_CLIPS_SELECTED")
        clips = db.execute(
            select(Clip).where(Clip.id.in_(clip_ids), Clip.project_id == project.id)
        ).scalars().all()
        if not clips:
            raise ValidationError(
                "The clips from this render job no longer exist.",
                hint="Approve clips and start a new render.",
                code="CLIPS_MISSING",
            )
        for clip in clips:
            if clip.status in ("FAILED", "RENDERING", "COMPLETED"):
                clip.status = "APPROVED"
            clip.render_error = None
        payload["clip_ids"] = [clip.id for clip in clips]
    else:
        if not project.source_path or not Path(project.source_path).exists():
            raise ValidationError(
                "The source video is missing, so analysis cannot be retried.",
                hint="Upload the video again.",
                code="SOURCE_MISSING",
            )
        if db.execute(select(Transcript.id).where(Transcript.project_id == project.id)).scalar_one_or_none() is None:
            payload = {}

    retry = Job(
        project_id=project.id,
        kind=job.kind,
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Retry queued",
        payload_json=payload,
    )
    db.add(retry)
    project.status = "QUEUED"
    project.error = None
    db.commit()
    db.refresh(retry)
    get_queue().notify()
    return JobCreateResponse(job=job_to_out(retry), message="Retry queued")


@router.post("/{job_id}/pause", response_model=JobOut)
def pause_job(job_id: str, db: Session = Depends(get_db)) -> JobOut:
    job = _get_job(db, job_id)
    if job.status in TERMINAL_JOB_STATES:
        raise ConflictError(
            "This job has already finished.",
            detail={"status": job.status},
            code="JOB_ALREADY_FINISHED",
        )
    if job.status == "PAUSED":
        raise ConflictError("This job is already paused.", code="JOB_ALREADY_PAUSED")

    payload = dict(job.payload_json or {})
    payload["_pause_state"] = {
        "status": job.status,
        "stage": job.stage,
        "message": job.message,
    }
    job.payload_json = payload
    job.status = "PAUSED"
    job.stage = "PAUSED"
    job.message = "Pausing at the next safe checkpoint"
    db.commit()
    get_queue().pause(job.id)
    db.refresh(job)
    return job_to_out(job)


@router.post("/{job_id}/resume", response_model=JobOut)
def resume_job(job_id: str, db: Session = Depends(get_db)) -> JobOut:
    job = _get_job(db, job_id)
    if job.status != "PAUSED":
        raise ConflictError("Only a paused job can be resumed.", code="JOB_NOT_PAUSED")

    payload = dict(job.payload_json or {})
    state = payload.pop("_pause_state", None) or {}
    job.payload_json = payload
    job.status = str(state.get("status") or "QUEUED")
    job.stage = str(state.get("stage") or "QUEUED")
    job.message = str(state.get("message") or "Resumed by user")
    db.commit()
    get_queue().resume(job.id)
    db.refresh(job)
    return job_to_out(job)


@router.post("/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: str, db: Session = Depends(get_db)) -> JobOut:
    job = _get_job(db, job_id)
    if job.status in TERMINAL_JOB_STATES:
        raise ConflictError(
            "This job has already finished.",
            detail={"status": job.status},
            code="JOB_ALREADY_FINISHED",
        )

    project = db.get(Project, job.project_id)

    if job.status == "QUEUED":
        job.status = "CANCELLED"
        job.stage = "CANCELLED"
        job.message = "Cancelled before it started"
        job.finished_at = utcnow()
        if project is not None:
            has_clips = db.execute(
                select(func.count(Clip.id)).where(Clip.project_id == project.id)
            ).scalar_one() > 0
            project.status = "READY" if has_clips else "UPLOADED"
            project.error = None
        db.commit()
    else:
        payload = dict(job.payload_json or {})
        payload.pop("_pause_state", None)
        job.payload_json = payload
        job.cancel_requested = True
        job.message = "Cancellation requested"
        db.commit()
        get_queue().cancel(job.id)

    db.refresh(job)
    return job_to_out(job)
