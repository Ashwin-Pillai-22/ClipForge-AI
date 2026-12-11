"""Project facecam detection and layout selection.

Detection is cached on ``Project.facecam_json`` against a source fingerprint.
The GET route lazily detects when the cache is missing or stale; POST /detect
forces a re-run after a source replacement.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.db.models import Project
from app.schemas.facecam import (
    FacecamSelectionUpdate,
    FacecamStateOut,
)
from app.services.facecam_detector import (
    _selection_is_manual,
    default_selection,
    detection_is_fresh,
    ensure_detection,
    resolve_selection,
    source_fingerprint,
)
from app.services.facecam_layout import FACE_CAM_LAYOUTS, default_position, plan_layouts
from app.services.video_editor import resolve_output_size

logger = get_logger("api.facecam")

router = APIRouter(prefix="/api/projects", tags=["facecam"])

AspectRatio = Literal["9:16", "16:9", "1:1"]
Resolution = Literal["720p", "1080p"]


def _get_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise NotFoundError("Project not found.", code="PROJECT_NOT_FOUND")
    return project


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _plans(project: Project, selection: dict, aspect_ratio: str, resolution: str) -> dict:
    canvas_width, canvas_height = resolve_output_size(aspect_ratio, resolution)
    return plan_layouts(
        source_width=int(project.width or 1920),
        source_height=int(project.height or 1080),
        facecam_region=selection.get("region"),
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        position=str(selection.get("position") or "top-right"),
        scale=float(selection.get("scale") or 1.0),
        custom=selection.get("custom"),
    )


def _state_response(
    project: Project,
    db: Session,
    *,
    aspect_ratio: str,
    resolution: str,
    force: bool = False,
) -> FacecamStateOut:
    existing = dict(project.facecam_json or {})
    path = Path(project.source_path or "")
    fingerprint = source_fingerprint(path) if path.exists() else ""
    cached = (not force) and detection_is_fresh(existing, fingerprint)

    state = ensure_detection(project, force=force)
    detection = state.get("detection") or {}
    if not state.get("selection"):
        state["selection"] = default_selection(detection)
    selection = resolve_selection(state)
    state["selection"] = selection

    project.facecam_json = state
    db.commit()
    db.refresh(project)

    canvas_width, canvas_height = resolve_output_size(aspect_ratio, resolution)
    return FacecamStateOut(
        project_id=project.id,
        fingerprint=str(state.get("fingerprint") or ""),
        detection=detection,
        selection=selection,
        default_selection=default_selection(detection),
        plans=_plans(project, selection, aspect_ratio, resolution),
        canvas={
            "width": canvas_width,
            "height": canvas_height,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
        },
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        cached=cached,
    )


@router.get("/{project_id}/facecam", response_model=FacecamStateOut)
def get_facecam(
    project_id: str,
    refresh: bool = Query(default=False),
    aspect_ratio: AspectRatio = Query(default="9:16"),
    resolution: Resolution = Query(default="1080p"),
    db: Session = Depends(get_db),
) -> FacecamStateOut:
    project = _get_project(db, project_id)
    return _state_response(
        project,
        db,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        force=refresh,
    )


@router.post("/{project_id}/facecam/detect", response_model=FacecamStateOut)
def redetect_facecam(
    project_id: str,
    aspect_ratio: AspectRatio = Query(default="9:16"),
    resolution: Resolution = Query(default="1080p"),
    db: Session = Depends(get_db),
) -> FacecamStateOut:
    project = _get_project(db, project_id)
    state = ensure_detection(project, force=True)
    detection = state.get("detection") or {}
    selection = state.get("selection") or {}
    # A forced re-detect keeps manual choices but refreshes an automatically
    # derived region so a corrected detection replaces an old false positive.
    if (
        not selection
        or not _selection_is_manual(selection, detection)
        or selection.get("layout") == "auto"
    ):
        state["selection"] = default_selection(detection)
    state["updated_at"] = _now()
    project.facecam_json = state
    db.commit()
    db.refresh(project)
    logger.info(
        "Facecam re-detected for project %s (composition=%s)",
        project.id,
        detection.get("composition"),
    )
    return _state_response(
        project,
        db,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
    )


@router.patch("/{project_id}/facecam", response_model=FacecamStateOut)
def update_facecam(
    project_id: str,
    payload: FacecamSelectionUpdate,
    aspect_ratio: AspectRatio = Query(default="9:16"),
    resolution: Resolution = Query(default="1080p"),
    db: Session = Depends(get_db),
) -> FacecamStateOut:
    project = _get_project(db, project_id)
    state = ensure_detection(project)
    detection = state.get("detection") or {}

    selection = {
        **resolve_selection(state),
        **payload.model_dump(exclude_unset=True),
        "source": "manual",
        "updated_at": _now(),
    }
    if selection.get("layout") == "auto":
        selection["layout"] = default_selection(detection).get("layout") or "off"
    if not selection.get("position") or selection.get("position") == "auto":
        selection["position"] = default_position(selection.get("region"))
    if selection.get("layout") in FACE_CAM_LAYOUTS and not selection.get("region"):
        raise ValidationError(
            "Select a facecam region before choosing this layout.",
            code="FACECAM_REGION_REQUIRED",
        )

    state["selection"] = selection
    state["updated_at"] = _now()
    project.facecam_json = state
    db.commit()
    db.refresh(project)
    logger.info(
        "Facecam selection updated for project %s (layout=%s)",
        project.id,
        selection.get("layout"),
    )
    return _state_response(
        project,
        db,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
    )
