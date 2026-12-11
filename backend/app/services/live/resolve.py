"""Live URL resolution helpers built on yt-dlp and ffprobe.

Only official/authorized ingestion paths are used: yt-dlp resolves the live
manifest the platform exposes, and ffprobe validates it. Nothing here bypasses
DRM, authentication or a platform's access controls.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.config import settings
from app.core.exceptions import AppError, ValidationError
from app.core.logging import get_logger
from app.core.process import run_command
from app.core.security import validate_source_url
from app.services.live.base import StreamInfo

logger = get_logger("services.live.resolve")

LIVE_CAPTURE_MAX_HEIGHT = 1080

_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
_TWITCH_HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv", "player.twitch.tv"}


def is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _YOUTUBE_HOSTS


def is_twitch_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _TWITCH_HOSTS


def is_hls_url(url: str) -> bool:
    path = (urlparse(url).path or "").lower()
    return ".m3u8" in path or ".m3u8" in (urlparse(url).query or "").lower()


def youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in {"youtu.be", "www.youtu.be"}:
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{6,64}", candidate or "") else None
    if "youtube.com" in host:
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] in {"live", "shorts", "embed"}:
            candidate = parts[1]
            return candidate if re.fullmatch(r"[A-Za-z0-9_-]{6,64}", candidate) else None
        query_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_id and re.fullmatch(r"[A-Za-z0-9_-]{6,64}", query_id):
            return query_id
    return None


def twitch_channel(url: str) -> str | None:
    parts = [part for part in urlparse(url).path.split("/") if part]
    if not parts:
        return None
    first = parts[0]
    if first.lower() in {"videos", "directory", "search", "settings", "subscriptions", "inventory"}:
        return None
    return first if re.fullmatch(r"[A-Za-z0-9_]{2,64}", first) else None


def _format_is_hls(fmt: dict[str, Any]) -> bool:
    protocol = str(fmt.get("protocol") or "").lower()
    url = str(fmt.get("url") or "").lower()
    return "m3u8" in protocol or ".m3u8" in url


def _has_video(fmt: dict[str, Any]) -> bool:
    return str(fmt.get("vcodec") or "none").lower() != "none"


def _has_audio(fmt: dict[str, Any]) -> bool:
    codec = str(fmt.get("acodec") or "").lower()
    if codec and codec != "none":
        return True
    # YouTube's audio-only HLS renditions report ``vcodec="none"`` but leave
    # ``acodec`` unset. Treat an explicit audio-only rendition as audio so the
    # separate track is captured instead of producing silent clips.
    vcodec = str(fmt.get("vcodec") or "").lower()
    return vcodec == "none"


def _height(fmt: dict[str, Any]) -> int:
    try:
        return int(fmt.get("height") or 0)
    except (TypeError, ValueError):
        return 0


def _fps(fmt: dict[str, Any]) -> float:
    try:
        return float(fmt.get("fps") or 0)
    except (TypeError, ValueError):
        return 0.0


def _codec_rank(codec: str | None, preferred: tuple[str, ...]) -> int:
    value = (codec or "").lower()
    for index, token in enumerate(preferred):
        if token in value:
            return len(preferred) - index
    return 0


def _format_score(fmt: dict[str, Any], *, audio: bool = False) -> tuple:
    if audio:
        return (
            _codec_rank(fmt.get("acodec"), ("aac", "mp4a", "opus")),
            int(fmt.get("abr") or fmt.get("tbr") or 0),
        )
    height = _height(fmt)
    # Prefer 1080p or lower for predictable capture cost, then resolution,
    # frame rate and the most compatible codecs.
    capped = height if 0 < height <= LIVE_CAPTURE_MAX_HEIGHT else 0
    return (
        capped,
        1 if 0 < height <= LIVE_CAPTURE_MAX_HEIGHT else 0,
        _codec_rank(fmt.get("vcodec"), ("h264", "avc1")),
        _fps(fmt),
        height,
        int(fmt.get("tbr") or 0),
    )


def pick_hls_formats(info: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return a video HLS format and an optional separate audio format."""
    formats = [fmt for fmt in (info.get("formats") or []) if fmt.get("url") and _format_is_hls(fmt)]
    combined = [fmt for fmt in formats if _has_video(fmt) and _has_audio(fmt)]
    if combined:
        return max(combined, key=_format_score), None

    videos = [fmt for fmt in formats if _has_video(fmt) and not _has_audio(fmt)]
    audios = [fmt for fmt in formats if _has_audio(fmt) and not _has_video(fmt)]
    if videos:
        video = max(videos, key=_format_score)
        audio = max(audios, key=lambda fmt: _format_score(fmt, audio=True)) if audios else None
        return video, audio

    # Some extractors expose only a manifest URL rather than per-format URLs.
    manifest = str(info.get("manifest_url") or info.get("url") or "")
    if ".m3u8" in manifest.lower():
        return {"url": manifest, "protocol": "m3u8", "vcodec": None, "acodec": None}, None

    raise ValidationError(
        "This live stream does not expose an HLS manifest that FFmpeg can capture.",
        hint=(
            "Live capture requires an HLS stream. Try a YouTube/Twitch live URL, "
            "or paste a direct .m3u8 URL. DRM-protected and members-only streams are not supported."
        ),
        code="LIVE_HLS_UNAVAILABLE",
    )


def _first_live_entry(info: dict[str, Any]) -> dict[str, Any]:
    if info.get("_type") not in {"playlist", "multi_video"} and not info.get("entries"):
        return info
    entries = [entry for entry in (info.get("entries") or []) if entry]
    for entry in entries:
        if entry.get("is_live") or entry.get("live_status") == "is_live":
            return entry
    if entries:
        return entries[0]
    return info


def _ytdlp_extract(url: str) -> dict[str, Any]:
    try:
        import yt_dlp  # type: ignore
    except Exception as exc:  # pragma: no cover - dependency guard
        raise AppError(
            "yt-dlp is not installed, so live URL resolution is unavailable.",
            detail=str(exc),
            hint="Install it with `pip install yt-dlp` and restart the backend.",
            code="YTDLP_MISSING",
        ) from exc

    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 25,
        "retries": 2,
        "extract_flat": False,
        "cachedir": False,
        "live_from_start": False,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        message = str(exc)
        hint = "Check that the stream is public and currently live."
        if "Private" in message or "members" in message.lower() or "Sign in" in message:
            hint = "This stream is private, members-only or requires sign-in. ClipForge does not bypass access controls."
        elif "Unsupported URL" in message:
            hint = "Paste a YouTube/Twitch live URL or a direct HLS (.m3u8) URL."
        elif "not currently live" in message.lower() or "live event will begin" in message.lower():
            hint = "The stream is not live yet. Start monitoring once it is live."
        raise AppError(
            "Could not resolve that live stream.",
            detail=message[:1200],
            hint=hint,
            code="LIVE_RESOLVE_FAILED",
        ) from exc
    if not info:
        raise ValidationError("The URL did not resolve to a live stream.", code="LIVE_RESOLVE_EMPTY")
    return _first_live_entry(info)


def resolve_ytdlp_stream(url: str, platform: str) -> StreamInfo:
    validate_source_url(url)
    info = _ytdlp_extract(url)
    if not (info.get("is_live") or info.get("live_status") == "is_live"):
        raise ValidationError(
            "This URL is not a live stream.",
            hint="Start monitoring once the stream is live, or paste a direct HLS URL.",
            code="NOT_LIVE",
        )

    video, audio = pick_hls_formats(info)
    title = str(info.get("title") or info.get("fulltitle") or "Live stream")[:300]
    thumbnail = info.get("thumbnail")
    if not thumbnail:
        thumbnails = info.get("thumbnails") or []
        thumbnail = thumbnails[-1].get("url") if thumbnails else None

    warnings: list[str] = []
    if audio is not None:
        warnings.append("The stream exposes separate video and audio HLS tracks; both are captured.")

    return StreamInfo(
        platform=platform,
        title=title,
        hls_url=str(video.get("url")),
        audio_url=str(audio.get("url")) if audio else None,
        thumbnail_url=str(thumbnail) if thumbnail else None,
        is_live=True,
        duration=float(info.get("duration") or 0.0) or None,
        video_codec=str(video.get("vcodec") or "") or None,
        audio_codec=str((audio or video).get("acodec") or "") or None,
        width=int(video.get("width") or 0) or None,
        height=_height(video) or None,
        fps=_fps(video) or None,
        extra={
            "id": info.get("id"),
            "webpage_url": info.get("webpage_url") or url,
            "channel": info.get("channel") or info.get("uploader"),
        },
        warnings=warnings,
    )


def probe_hls_stream(url: str, timeout: int = 25) -> dict[str, Any]:
    validate_source_url(url)
    result = run_command(
        [
            settings.ffprobe_binary,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            url,
        ],
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise ValidationError(
            "The HLS URL could not be read by FFmpeg.",
            detail=result.stderr_tail or "ffprobe returned no data.",
            hint="Check that the URL is a public, currently live .m3u8 manifest.",
            code="HLS_UNREADABLE",
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValidationError(
            "The HLS manifest returned an unexpected response.",
            detail=str(exc),
            code="HLS_INVALID",
        ) from exc


def streams_from_probe(data: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), None)
    return video, audio


def preview_for(platform: str, info: StreamInfo, original_url: str) -> tuple[str | None, str]:
    if platform == "youtube":
        video_id = youtube_video_id(original_url) or (info.extra.get("id") if info.extra else None)
        if video_id:
            return f"https://www.youtube.com/embed/{video_id}?autoplay=1&mute=1", "iframe"
    if platform == "twitch":
        channel = twitch_channel(original_url)
        if channel:
            parent = urlparse(settings.frontend_base_url).hostname or "localhost"
            return (
                f"https://player.twitch.tv/?channel={channel}&parent={parent}&muted=true&autoplay=true",
                "iframe",
            )
    if platform == "hls" and info.hls_url:
        return info.hls_url, "video"
    return None, "none"


def safe_title(value: str, fallback: str = "Live stream") -> str:
    cleaned = re.sub(r"\s+", " ", (value or "").strip())
    return (cleaned or fallback)[:300]
