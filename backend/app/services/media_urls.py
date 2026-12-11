"""Cache-busted URLs for media served by the API.

The file endpoints already return ETags and support byte ranges. Adding a
monotonic version to the URL makes the browser discard an old <video> cache
entry immediately after a re-render or clip edit instead of waiting for a
max-age refresh.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _version(value: datetime | None) -> str:
    if value is None:
        return "0"
    try:
        return str(int(value.timestamp() * 1000))
    except (AttributeError, OverflowError, OSError, ValueError):
        return "0"


def clip_video_url(clip: Any) -> str:
    stamp = _version(getattr(clip, "rendered_at", None) or getattr(clip, "updated_at", None))
    return f"/api/clips/{clip.id}/video?v={stamp}"


def clip_preview_url(clip: Any) -> str:
    stamp = _version(getattr(clip, "updated_at", None))
    return f"/api/clips/{clip.id}/preview?v={stamp}"


def clip_thumbnail_url(clip: Any) -> str:
    stamp = _version(getattr(clip, "updated_at", None))
    return f"/api/clips/{clip.id}/thumbnail?v={stamp}"


def project_thumbnail_url(project: Any) -> str:
    stamp = _version(getattr(project, "updated_at", None))
    return f"/api/projects/{project.id}/thumbnail?v={stamp}"


def live_clip_video_url(row: Any) -> str:
    stamp = _version(getattr(row, "updated_at", None))
    return f"/api/live/clips/{row.id}/video?v={stamp}"


def live_clip_thumbnail_url(row: Any) -> str:
    stamp = _version(getattr(row, "updated_at", None))
    return f"/api/live/clips/{row.id}/thumbnail?v={stamp}"
