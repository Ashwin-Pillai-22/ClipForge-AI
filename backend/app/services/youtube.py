"""Authorized URL ingestion via yt-dlp.

Only content the user owns or is authorized to process should be downloaded.
The API validates the URL first (public http/https, no private ranges).
"""

from __future__ import annotations

from pathlib import Path

from app.config import settings
from app.core.exceptions import AppError, ValidationError
from app.core.logging import get_logger
from app.core.security import validate_source_url

logger = get_logger("services.youtube")


def build_format_selector(max_height: int) -> str:
    """Prefer the highest-resolution source available, not just MP4.

    Restricting to ``ext=mp4`` silently caps many sites at 720p/1080p even
    when 1440p/2160p streams exist. We fetch the best video stream and the
    best AAC audio when possible, then merge to MP4. SDR is preferred because
    the renderer does not tone-map HDR. The height cap keeps downloads
    practical (and sharp enough for a 1080x1920 crop).
    """
    cap = f"[height<={max_height}]" if max_height > 0 else ""
    if not cap:
        return (
            "bv*[dynamic_range=SDR]+ba[ext=m4a]/"
            "bv*+ba[ext=m4a]/"
            "bv*+ba/b"
        )
    return (
        f"bv*{cap}[dynamic_range=SDR]+ba[ext=m4a]/"
        f"bv*{cap}+ba[ext=m4a]/"
        f"bv*{cap}+ba/"
        f"b{cap}/"
        "bv*+ba/b"
    )


def download_url(url: str, target_dir: Path, project_id: str, max_bytes: int) -> Path:
    validate_source_url(url)
    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        import yt_dlp  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise AppError(
            "yt-dlp is not installed, so URL ingestion is unavailable.",
            detail=str(exc),
            hint="Install it with `pip install yt-dlp`, or download the video and upload the file instead.",
            code="YTDLP_MISSING",
        ) from exc

    outtmpl = str(target_dir / f"{project_id}.%(ext)s")
    options = {
        "outtmpl": outtmpl,
        "format": build_format_selector(settings.download_max_height),
        # Highest resolution first, then frame rate, then the most compatible
        # codecs as tie-breakers.
        "format_sort": ["res", "fps", "vcodec:h264", "acodec:aac"],
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "max_filesize": max_bytes,
        "concurrent_fragment_downloads": 4,
        "socket_timeout": 30,
        "retries": 2,
        "overwrites": True,
    }

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise ValidationError("The URL did not resolve to a downloadable video.", code="URL_NO_MEDIA")
            if info.get("_type") == "playlist":
                raise ValidationError(
                    "Playlist URLs are not supported.",
                    hint="Paste a link to a single video.",
                    code="PLAYLIST_NOT_SUPPORTED",
                )
    except ValidationError:
        raise
    except Exception as exc:
        message = str(exc)
        hint = "Check that the URL is public and that you are authorized to download it."
        if "Private video" in message or "Sign in" in message:
            hint = "This video is private or requires sign-in. Download it yourself and upload the file."
        elif "Unsupported URL" in message:
            hint = "This site is not supported by yt-dlp. Download the video and upload the file instead."
        raise AppError(
            "Could not download the video from that URL.",
            detail=message[:1200],
            hint=hint,
            code="URL_DOWNLOAD_FAILED",
        ) from exc

    candidates = sorted(
        [p for p in target_dir.glob(f"{project_id}.*") if p.is_file() and p.suffix.lower() not in {".part", ".ytdl"}],
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if not candidates:
        raise AppError(
            "The download finished but no output file was found.",
            hint="Try again, or upload the video file directly.",
            code="URL_NO_OUTPUT",
        )
    path = candidates[0]
    if path.stat().st_size > max_bytes:
        path.unlink(missing_ok=True)
        raise ValidationError(
            "Downloaded file exceeds the configured size limit.",
            hint="Raise MAX_UPLOAD_MB or choose a shorter video.",
            code="FILE_TOO_LARGE",
        )
    logger.info(
        "Downloaded %s (%sx%s @ %s fps, %.1f MB)",
        path.name,
        info.get("width") or "?",
        info.get("height") or "?",
        info.get("fps") or "?",
        path.stat().st_size / 1024**2,
    )
    return path
