"""Rendered-media validation and signed public URLs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import timezone
from pathlib import Path

from app.config import settings
from app.core.exceptions import AppError, ValidationError
from app.core.logging import get_logger
from app.core.secrets import sign_media_token, verify_media_token
from app.db.models import Clip
from app.services.publishing.errors import PublishingError
from app.services.video_analyzer import MediaInfo, probe_media

logger = get_logger("services.publishing.media")

YOUTUBE_MAX_FILE_BYTES = 256 * 1024**3
INSTAGRAM_MAX_FILE_BYTES = 1024**3  # Meta documents a 1 GB Reels limit
INSTAGRAM_MIN_SEC = 3.0
INSTAGRAM_MAX_SEC = 900.0
INSTAGRAM_MIN_WIDTH = 540
INSTAGRAM_MIN_HEIGHT = 960
INSTAGRAM_MIN_RATIO = 0.50
INSTAGRAM_MAX_RATIO = 0.62
RECOMMENDED_WIDTH = 1080
RECOMMENDED_HEIGHT = 1920


@dataclass
class MediaCompatibility:
    platform: str
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: MediaInfo | None = None

    @property
    def aspect_ratio(self) -> float | None:
        return self.info.aspect_ratio if self.info else None

    def add_error(self, message: str) -> None:
        self.ok = False
        self.errors.append(message)

    def add_warning(self, message: str) -> None:
        self.warnings.append(message)


def render_fingerprint(clip: Clip) -> str:
    """Identity of one rendered file.

    Retrying a failed upload reuses the job for this fingerprint. Re-rendering
    changes ``rendered_at`` (and usually the file), producing a new job instead
    of silently uploading a different video under the old result.
    """
    rendered_at = clip.rendered_at
    if rendered_at is not None and rendered_at.tzinfo is None:
        rendered_at = rendered_at.replace(tzinfo=timezone.utc)
    payload = "|".join(
        [
            clip.id,
            clip.output_path or "",
            str(clip.file_size or ""),
            rendered_at.isoformat() if rendered_at else "",
            f"{clip.out_width or ''}x{clip.out_height or ''}",
            str(clip.render_ms or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def resolve_output_path(clip: Clip) -> Path:
    if not clip.output_path:
        raise ValidationError(
            "This clip has not been rendered yet.",
            hint="Render the clip before publishing it.",
            code="CLIP_NOT_RENDERED",
        )
    path = Path(clip.output_path)
    if not path.exists() or not path.is_file():
        raise ValidationError(
            "The rendered file is missing from storage.",
            hint="Render the clip again, then publish.",
            code="RENDER_FILE_MISSING",
        )
    from app.core.security import ensure_within_storage

    ensure_within_storage(path)
    return path


def probe_for_publish(path: Path) -> MediaInfo:
    """Probe a rendered clip without the source-upload duration limits."""
    return probe_media(path, validate=False)


THUMBNAIL_EXTENSIONS = (".jpg", ".jpeg", ".png")


def custom_thumbnail_path(clip_id: str) -> Path | None:
    """Return the user-uploaded YouTube thumbnail for a clip, if any."""
    for extension in THUMBNAIL_EXTENSIONS:
        candidate = settings.publish_thumbnails_dir / f"{clip_id}{extension}"
        if candidate.is_file():
            return candidate
    return None


def check_platform(clip: Clip, platform: str) -> MediaCompatibility:
    compatibility = MediaCompatibility(platform=platform)
    try:
        path = resolve_output_path(clip)
    except AppError as exc:
        compatibility.add_error(exc.message)
        return compatibility

    try:
        info = probe_for_publish(path)
    except AppError as exc:
        compatibility.add_error(exc.message)
        return compatibility
    compatibility.info = info

    fmt = (info.format_name or "").lower()
    if "mp4" not in fmt:
        compatibility.add_error("The file is not an MP4 container.")
    if (info.video_codec or "").lower() not in {"h264", "hevc"}:
        compatibility.add_error(
            f"Video codec {info.video_codec or 'unknown'} is not supported. Use H.264 (or HEVC)."
        )
    if info.has_audio and (info.audio_codec or "").lower() != "aac":
        compatibility.add_error(
            f"Audio codec {info.audio_codec or 'unknown'} is not supported. Use AAC audio."
        )
    if not info.has_audio:
        compatibility.add_warning("This clip has no audio track.")
    if not info.width or not info.height:
        compatibility.add_error("Video dimensions could not be read.")
        return compatibility

    ratio = info.aspect_ratio or 0.0
    if platform == "youtube":
        _check_youtube(info, compatibility)
    elif platform == "instagram":
        _check_instagram(info, compatibility, ratio)
    else:
        compatibility.add_error(f"Unknown platform: {platform}")
    return compatibility


def _check_youtube(info: MediaInfo, compatibility: MediaCompatibility) -> None:
    assert info.width and info.height
    if info.height < info.width:
        compatibility.add_error(
            "YouTube Shorts require a vertical or square video. Render this clip in 9:16 before publishing."
        )
    if info.duration > settings.youtube_shorts_max_sec:
        compatibility.add_error(
            f"This clip is {info.duration:.0f}s. Shorts are limited to {settings.youtube_shorts_max_sec}s."
        )
    if info.duration <= 0:
        compatibility.add_error("The clip duration could not be read.")
    if info.size_bytes > YOUTUBE_MAX_FILE_BYTES:
        compatibility.add_error("The file exceeds YouTube's 256 GB upload limit.")
    if info.fps and info.fps > 60:
        compatibility.add_error(f"{info.fps:.1f} fps is above YouTube's 60 fps limit.")
    elif info.fps and info.fps < 15:
        compatibility.add_warning(f"{info.fps:.1f} fps is unusually low for Shorts.")
    if info.width < RECOMMENDED_WIDTH or info.height < RECOMMENDED_HEIGHT:
        compatibility.add_warning(
            f"{info.width}×{info.height} is below the recommended {RECOMMENDED_WIDTH}×{RECOMMENDED_HEIGHT}."
        )
    if (info.video_codec or "").lower() == "hevc":
        compatibility.add_warning("HEVC is accepted, but H.264 is the most broadly compatible codec.")


def _check_instagram(info: MediaInfo, compatibility: MediaCompatibility, ratio: float) -> None:
    assert info.width and info.height
    if not (INSTAGRAM_MIN_RATIO <= ratio <= INSTAGRAM_MAX_RATIO):
        compatibility.add_error(
            f"Instagram Reels need a 9:16 vertical video (got {info.width}×{info.height}). "
            "Render this clip in 9:16 before publishing."
        )
    if info.width < INSTAGRAM_MIN_WIDTH or info.height < INSTAGRAM_MIN_HEIGHT:
        compatibility.add_error(
            f"Instagram Reels need at least {INSTAGRAM_MIN_WIDTH}×{INSTAGRAM_MIN_HEIGHT} "
            f"(got {info.width}×{info.height})."
        )
    if info.duration < INSTAGRAM_MIN_SEC:
        compatibility.add_error(f"Instagram Reels must be at least {INSTAGRAM_MIN_SEC:.0f}s long.")
    if info.duration > INSTAGRAM_MAX_SEC:
        compatibility.add_error("Instagram Reels must be 15 minutes or shorter.")
    if info.size_bytes > min(INSTAGRAM_MAX_FILE_BYTES, settings.instagram_max_file_mb * 1024**2):
        compatibility.add_error(f"The file exceeds Instagram's {settings.instagram_max_file_mb} MB limit.")
    if info.fps and not (23 <= info.fps <= 60):
        compatibility.add_error(f"Instagram Reels require 23–60 fps (got {info.fps:.1f}).")
    if info.width < RECOMMENDED_WIDTH or info.height < RECOMMENDED_HEIGHT:
        compatibility.add_warning(
            f"{info.width}×{info.height} is below the recommended {RECOMMENDED_WIDTH}×{RECOMMENDED_HEIGHT}."
        )
    if (info.video_codec or "").lower() == "hevc":
        compatibility.add_warning("HEVC is accepted, but H.264 is the most broadly compatible codec.")


def signed_media_url(clip_id: str, job_id: str) -> str:
    """Create the temporary HTTPS URL Meta will fetch.

    There is deliberately no localhost fallback: Meta cannot reach it, and
    pretending otherwise would produce a confusing container failure later.
    """
    if not settings.instagram_media_ready:
        raise PublishingError(
            "Instagram needs a public HTTPS URL for the rendered video.",
            platform="instagram",
            retryable=False,
            hint=(
                "Set PUBLIC_BASE_URL to a public HTTPS origin that reaches this backend "
                "(for example an ngrok or Cloudflare Tunnel URL), then restart the backend."
            ),
            code="PUBLIC_BASE_URL_REQUIRED",
        )
    token = sign_media_token(
        {"clip_id": clip_id, "job_id": job_id, "purpose": "instagram_media"},
        ttl_sec=settings.media_url_ttl_sec,
    )
    return f"{settings.public_base_url}/api/publish/media/{token}"


def verify_media_url_token(token: str, *, job_id: str | None = None) -> dict:
    payload = verify_media_token(token)
    if payload.get("purpose") != "instagram_media":
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID")
    if job_id and payload.get("job_id") != job_id:
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID")
    return payload
