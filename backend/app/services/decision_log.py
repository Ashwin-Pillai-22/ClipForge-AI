"""Best-effort append-only decision and feedback logging.

Every clip decision is recorded with enough context to be inspectable now and
usable as a future training label. Logging is intentionally non-fatal: a review
action must never fail because the audit row could not be written.
"""

from __future__ import annotations

from typing import Any

from app.core.logging import get_logger
from app.db.models import MomentDecisionEvent, utcnow
from app.db.session import session_scope

logger = get_logger("services.decision_log")

_EVENT_TYPES = {
    "approved",
    "rejected",
    "timing_adjusted",
    "metadata_edited",
    "downloaded",
    "deleted",
    "candidate_rejected",
    "live_detected",
    "live_clip_created",
    "live_clip_clipped",
}


def record_decision_event(
    *,
    event_type: str,
    decision: str | None = None,
    source: str = "user",
    reason: str | None = None,
    project_id: str | None = None,
    clip_id: str | None = None,
    live_clip_id: str | None = None,
    moment_id: str | None = None,
    session_id: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> str | None:
    """Append one decision event; return its id, or ``None`` when logging failed."""

    if event_type not in _EVENT_TYPES:
        event_type = "candidate_rejected" if "reject" in event_type else "approved"
    event_id: str | None = None
    try:
        with session_scope() as db:
            event = MomentDecisionEvent(
                event_type=event_type,
                decision=(decision or None),
                source=source[:20],
                reason=(reason or None),
                project_id=project_id,
                clip_id=clip_id,
                live_clip_id=live_clip_id,
                moment_id=moment_id,
                session_id=session_id,
                before_json=dict(before or {}),
                after_json=dict(after or {}),
                created_at=utcnow(),
            )
            db.add(event)
            db.flush()
            event_id = event.id
    except Exception:  # pragma: no cover - audit logging must not break UX
        logger.debug("Could not record %s decision event", event_type, exc_info=True)
    return event_id


def recent_decision_events(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent audit rows for diagnostics and future label export."""

    from sqlalchemy import select

    with session_scope() as db:
        rows = db.execute(
            select(MomentDecisionEvent)
            .order_by(MomentDecisionEvent.created_at.desc())
            .limit(max(1, min(int(limit), 1000)))
        ).scalars().all()
        return [
            {
                "id": row.id,
                "event_type": row.event_type,
                "decision": row.decision,
                "source": row.source,
                "reason": row.reason,
                "project_id": row.project_id,
                "clip_id": row.clip_id,
                "live_clip_id": row.live_clip_id,
                "moment_id": row.moment_id,
                "session_id": row.session_id,
                "before": row.before_json,
                "after": row.after_json,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
