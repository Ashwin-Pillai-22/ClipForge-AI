"""Auto process & publish endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.exceptions import NotFoundError
from app.db.models import Project
from app.schemas.auto_process import (
    AutoProcessMetadataUpdate,
    AutoProcessRequest,
    AutoProcessRunListOut,
    AutoProcessRunOut,
    PublishClipRequest,
)
from app.services import auto_process

router = APIRouter(prefix="/api", tags=["auto-process"])


def _get_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise NotFoundError("Project not found.", code="PROJECT_NOT_FOUND")
    return project


@router.post(
    "/projects/{project_id}/auto-process",
    response_model=AutoProcessRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_auto_process_run(
    project_id: str,
    payload: AutoProcessRequest,
    db: Session = Depends(get_db),
) -> AutoProcessRunOut:
    project = _get_project(db, project_id)
    run = auto_process.create_run(db, project, payload.config)
    return auto_process.serialize_run(db, run)


@router.get("/projects/{project_id}/auto-process", response_model=AutoProcessRunOut)
def get_project_auto_process_run(project_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    _get_project(db, project_id)
    run = auto_process.latest_run(db, project_id)
    if run is None:
        raise NotFoundError(
            "This project has no auto process run yet.",
            code="AUTO_PROCESS_NOT_FOUND",
        )
    return auto_process.serialize_run(db, run)


@router.get("/auto-process/runs", response_model=AutoProcessRunListOut)
def list_auto_process_runs(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> AutoProcessRunListOut:
    runs = auto_process.list_runs(db, project_id=project_id, limit=limit)
    return AutoProcessRunListOut(
        items=[auto_process.serialize_run(db, run) for run in runs],
        total=len(runs),
    )


@router.get("/auto-process/runs/{run_id}", response_model=AutoProcessRunOut)
def get_auto_process_run(run_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    run = auto_process.get_run(db, run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/runs/{run_id}/cancel", response_model=AutoProcessRunOut)
def cancel_auto_process_run(run_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    run = auto_process.cancel_run(db, run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/runs/{run_id}/approve-all", response_model=AutoProcessRunOut)
def approve_all_auto_process_clips(run_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    run = auto_process.approve_all(db, run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/clips/{row_id}/retry", response_model=AutoProcessRunOut)
def retry_auto_process_clip(row_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    row = auto_process.retry_clip(db, row_id)
    run = auto_process.get_run(db, row.run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/clips/{row_id}/rerender", response_model=AutoProcessRunOut)
def rerender_auto_process_clip(row_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    row = auto_process.rerender_clip(db, row_id)
    run = auto_process.get_run(db, row.run_id)
    return auto_process.serialize_run(db, run)


@router.put("/auto-process/clips/{row_id}/metadata", response_model=AutoProcessRunOut)
def update_auto_process_clip_metadata(
    row_id: str,
    payload: AutoProcessMetadataUpdate,
    db: Session = Depends(get_db),
) -> AutoProcessRunOut:
    row = auto_process.update_metadata(db, row_id, payload)
    run = auto_process.get_run(db, row.run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/clips/{row_id}/approve", response_model=AutoProcessRunOut)
def approve_auto_process_clip(row_id: str, db: Session = Depends(get_db)) -> AutoProcessRunOut:
    row = auto_process.approve_clip(db, row_id)
    run = auto_process.get_run(db, row.run_id)
    return auto_process.serialize_run(db, run)


@router.post("/auto-process/clips/{row_id}/publish", response_model=AutoProcessRunOut)
def publish_auto_process_clip(
    row_id: str,
    payload: PublishClipRequest,
    db: Session = Depends(get_db),
) -> AutoProcessRunOut:
    row = auto_process.publish_clip(db, row_id, payload)
    run = auto_process.get_run(db, row.run_id)
    return auto_process.serialize_run(db, run)
