"""Live stream monitoring, dashboard and live clip library endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.files import stream_file
from app.core.exceptions import NotFoundError
from app.db.models import Clip, LiveClip
from app.schemas.live import (
    ClipMomentRequest,
    LiveClipListOut,
    LiveClipOut,
    LiveClipUpdate,
    LiveDashboardOut,
    LiveEventOut,
    LiveMomentOut,
    LivePlatformsOut,
    LiveSessionCreate,
    LiveSessionListOut,
    LiveSessionOut,
    LiveSessionUpdate,
    ManualClipRequest,
)
from app.services.decision_log import record_decision_event
from app.services.live.manager import manager

router = APIRouter(prefix="/api/live", tags=["live"])


# ---------------------------------------------------------------------------
# Platform capabilities
# ---------------------------------------------------------------------------


@router.get("/platforms", response_model=LivePlatformsOut)
def live_platforms(db: Session = Depends(get_db)) -> LivePlatformsOut:
    return manager.platforms(db)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


@router.get("/sessions", response_model=LiveSessionListOut)
def list_sessions(
    db: Session = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
) -> LiveSessionListOut:
    items = manager.list_sessions(db, limit=limit)
    return LiveSessionListOut(items=items, total=len(items))


@router.post(
    "/sessions",
    response_model=LiveSessionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_session(payload: LiveSessionCreate, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.create_session(db, payload)


@router.get("/sessions/{session_id}", response_model=LiveSessionOut)
def get_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.get_session(db, session_id)


@router.patch("/sessions/{session_id}", response_model=LiveSessionOut)
def update_session(
    session_id: str, payload: LiveSessionUpdate, db: Session = Depends(get_db)
) -> LiveSessionOut:
    return manager.update_session(db, session_id, payload)


@router.post("/sessions/{session_id}/pause", response_model=LiveSessionOut)
def pause_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.pause_session(db, session_id)


@router.post("/sessions/{session_id}/resume", response_model=LiveSessionOut)
def resume_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.resume_session(db, session_id)


@router.post("/sessions/{session_id}/stop", response_model=LiveSessionOut)
def stop_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.stop_session(db, session_id, status="STOPPED")


@router.post("/sessions/{session_id}/disconnect", response_model=LiveSessionOut)
def disconnect_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.stop_session(db, session_id, status="DISCONNECTED")


@router.post("/sessions/{session_id}/reconnect", response_model=LiveSessionOut)
def reconnect_session(session_id: str, db: Session = Depends(get_db)) -> LiveSessionOut:
    return manager.reconnect_session(db, session_id)


@router.get("/sessions/{session_id}/dashboard", response_model=LiveDashboardOut)
def session_dashboard(session_id: str, db: Session = Depends(get_db)) -> LiveDashboardOut:
    return manager.dashboard(db, session_id)


@router.get("/sessions/{session_id}/events", response_model=list[LiveEventOut])
def session_events(
    session_id: str,
    db: Session = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[LiveEventOut]:
    return manager.list_events(db, session_id, limit=limit)


@router.get("/sessions/{session_id}/moments", response_model=list[LiveMomentOut])
def session_moments(
    session_id: str,
    db: Session = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[LiveMomentOut]:
    return manager.list_moments(db, session_id, limit=limit)


# ---------------------------------------------------------------------------
# Clip capture
# ---------------------------------------------------------------------------


@router.post(
    "/sessions/{session_id}/manual-clip",
    response_model=LiveClipOut,
    status_code=status.HTTP_201_CREATED,
)
def manual_clip(
    session_id: str, payload: ManualClipRequest, db: Session = Depends(get_db)
) -> LiveClipOut:
    result = manager.manual_clip(db, session_id, payload)
    record_decision_event(
        event_type="live_clip_clipped",
        decision="keep",
        source="user",
        session_id=session_id,
        live_clip_id=result.id,
        clip_id=result.clip_id,
        project_id=result.project_id,
        after={"mode": "manual", "viral_score": result.viral_score},
    )
    return result


@router.post(
    "/sessions/{session_id}/moments/{moment_id}/clip",
    response_model=LiveClipOut,
    status_code=status.HTTP_201_CREATED,
)
def clip_moment(
    session_id: str,
    moment_id: str,
    payload: ClipMomentRequest,
    db: Session = Depends(get_db),
) -> LiveClipOut:
    result = manager.clip_moment(db, session_id, moment_id, payload)
    record_decision_event(
        event_type="live_clip_clipped",
        decision="keep",
        source="user",
        session_id=session_id,
        moment_id=moment_id,
        live_clip_id=result.id,
        clip_id=result.clip_id,
        project_id=result.project_id,
        after={"mode": "manual", "viral_score": result.viral_score},
    )
    return result


# ---------------------------------------------------------------------------
# Live clip library
# ---------------------------------------------------------------------------


@router.get("/clips", response_model=LiveClipListOut)
def list_live_clips(
    db: Session = Depends(get_db),
    platform: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    min_score: float | None = Query(default=None, ge=0, le=100),
    sort: str = Query(default="recent", pattern="^(recent|score|oldest)$"),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> LiveClipListOut:
    items, total = manager.list_clips(
        db,
        platform=platform,
        session_id=session_id,
        search=search,
        min_score=min_score,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return LiveClipListOut(items=items, total=total)


@router.get("/clips/{live_clip_id}", response_model=LiveClipOut)
def get_live_clip(live_clip_id: str, db: Session = Depends(get_db)) -> LiveClipOut:
    return manager.get_clip(db, live_clip_id)


@router.patch("/clips/{live_clip_id}", response_model=LiveClipOut)
def rename_live_clip(
    live_clip_id: str, payload: LiveClipUpdate, db: Session = Depends(get_db)
) -> LiveClipOut:
    return manager.rename_clip(db, live_clip_id, payload.title)


@router.delete("/clips/{live_clip_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_live_clip(live_clip_id: str, db: Session = Depends(get_db)) -> None:
    row = db.get(LiveClip, live_clip_id)
    snapshot = {
        "title": row.title,
        "viral_score": row.viral_score,
        "start_offset": row.start_offset,
        "end_offset": row.end_offset,
    } if row is not None else {}
    session_id = row.session_id if row is not None else None
    manager.delete_clip(live_clip_id)
    # Deletion is a weak signal only: the user may be cleaning up storage, not
    # saying the moment was bad. Record context rather than a hard negative.
    record_decision_event(
        event_type="deleted",
        decision="removed",
        source="user",
        session_id=session_id,
        live_clip_id=live_clip_id,
        clip_id=(row.clip_id if row is not None else None),
        project_id=(row.project_id if row is not None else None),
        reason="Live clip removed from library; not treated as a definitive negative.",
        before=snapshot,
    )


@router.post("/clips/{live_clip_id}/retry", response_model=LiveClipOut)
def retry_live_clip(live_clip_id: str, db: Session = Depends(get_db)) -> LiveClipOut:
    return manager.retry_clip(db, live_clip_id)


def _live_clip_row(db: Session, live_clip_id: str) -> LiveClip:
    row = db.get(LiveClip, live_clip_id)
    if row is None:
        raise NotFoundError("Live clip not found.", code="LIVE_CLIP_NOT_FOUND")
    return row


@router.get("/clips/{live_clip_id}/video")
def live_clip_video(live_clip_id: str, request: Request, db: Session = Depends(get_db)):
    row = _live_clip_row(db, live_clip_id)
    clip = db.get(Clip, row.clip_id)
    path = Path(row.file_path) if row.file_path else None
    if (path is None or not path.exists()) and clip and clip.output_path:
        path = Path(clip.output_path)
    if path is None or not path.exists():
        raise NotFoundError(
            "The captured clip file is missing.",
            hint="The clip may have been removed from storage.",
            code="LIVE_CLIP_FILE_MISSING",
        )
    return stream_file(request, path, media_type="video/mp4")


@router.get("/clips/{live_clip_id}/thumbnail")
def live_clip_thumbnail(live_clip_id: str, request: Request, db: Session = Depends(get_db)):
    row = _live_clip_row(db, live_clip_id)
    clip = db.get(Clip, row.clip_id)
    candidates = [
        Path(row.thumbnail_path) if row.thumbnail_path else None,
        Path(clip.thumbnail_path) if clip and clip.thumbnail_path else None,
    ]
    for candidate in candidates:
        if candidate is not None and candidate.exists():
            return stream_file(request, candidate, media_type="image/jpeg")
    raise NotFoundError("No thumbnail is available for this clip.", code="THUMBNAIL_MISSING")


@router.get("/clips/{live_clip_id}/download")
def download_live_clip(live_clip_id: str, db: Session = Depends(get_db)) -> FileResponse:
    row = _live_clip_row(db, live_clip_id)
    clip = db.get(Clip, row.clip_id)
    rendered = Path(clip.output_path) if clip and clip.output_path else None
    raw = Path(row.file_path) if row.file_path else None
    path = rendered if rendered and rendered.exists() else raw
    if path is None or not path.exists():
        raise NotFoundError(
            "The clip file is missing.",
            hint="The clip may have been removed from storage.",
            code="LIVE_CLIP_FILE_MISSING",
        )
    filename = f"{row.title[:80].replace('/', '-') or 'live-clip'}.mp4"
    record_decision_event(
        event_type="downloaded",
        decision="keep",
        source="user",
        session_id=row.session_id,
        live_clip_id=row.id,
        clip_id=row.clip_id,
        project_id=row.project_id,
        after={"viral_score": row.viral_score, "title": row.title},
    )
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=filename,
        headers={"Cache-Control": "private, max-age=0, must-revalidate"},
    )
