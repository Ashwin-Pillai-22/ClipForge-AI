"""Global Auto Edit & Upload settings and manual queueing."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.exceptions import NotFoundError
from app.db.models import Clip, Project
from app.schemas.auto_edit import AutoEditSettingsOut, AutoEditSettingsUpdate
from app.schemas.auto_process import AutoProcessRequest, AutoProcessRunOut
from app.services import auto_edit

router = APIRouter(prefix="/api", tags=["auto-edit"])


@router.get("/settings/auto-edit", response_model=AutoEditSettingsOut)
def get_auto_edit_settings(db: Session = Depends(get_db)) -> AutoEditSettingsOut:
    return auto_edit.serialize_settings(db, auto_edit.get_settings(db))


@router.put("/settings/auto-edit", response_model=AutoEditSettingsOut)
def update_auto_edit_settings(
    payload: AutoEditSettingsUpdate,
    db: Session = Depends(get_db),
) -> AutoEditSettingsOut:
    return auto_edit.save_settings(db, payload)


@router.post(
    "/clips/{clip_id}/auto-edit",
    response_model=AutoProcessRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def auto_edit_clip(
    clip_id: str,
    payload: AutoProcessRequest | None = None,
    db: Session = Depends(get_db),
) -> AutoProcessRunOut:
    """Queue one existing clip through the saved editing defaults.

    An optional config is accepted for parity with the existing auto-process
    endpoint; global defaults are used when it is omitted.
    """

    from app.services import auto_process

    clip = db.get(Clip, clip_id)
    if clip is None:
        raise NotFoundError("Clip not found.", code="CLIP_NOT_FOUND")
    project = db.get(Project, clip.project_id)
    if project is None:
        raise NotFoundError("Project not found.", code="PROJECT_NOT_FOUND")
    if payload is not None:
        # An explicit config wins over saved defaults; the caller can only
        # ever target this one clip through this endpoint.
        payload.config.clip_ids = [clip_id]
        run = auto_process.create_run(db, project, payload.config)
    else:
        run = auto_edit.enqueue_auto_edit(db, project, [clip_id], trigger="manual")
        if run is None:
            raise NotFoundError(
                "The clip could not be queued for editing.", code="AUTO_EDIT_NOT_QUEUED"
            )
    return auto_process.serialize_run(db, run)
