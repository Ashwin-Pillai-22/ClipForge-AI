"""Media probing, validation and source thumbnails via ffprobe/ffmpeg."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config import settings
from app.core.exceptions import DiskSpaceError, MediaUnreadableError, UnsupportedMediaError, ValidationError
from app.core.logging import get_logger
from app.core.process import run_command

logger = get_logger("services.video_analyzer")


@dataclass
class MediaInfo:
    duration: float
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    audio_channels: int | None
    sample_rate: int | None
    has_audio: bool
    size_bytes: int
    format_name: str | None = None
    rotation: int = 0
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """JSON-safe representation for queued job payloads and caches."""

        return asdict(self)

    @property
    def is_landscape(self) -> bool:
        return bool(self.width and self.height and self.width > self.height)

    @property
    def aspect_ratio(self) -> float | None:
        if self.width and self.height:
            return self.width / self.height
        return None


def _parse_fps(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        if "/" in value:
            num, den = value.split("/", 1)
            den_f = float(den)
            return round(float(num) / den_f, 3) if den_f else None
        return round(float(value), 3)
    except (ValueError, ZeroDivisionError):
        return None


def _rotation_from_stream(stream: dict) -> int:
    rotation = 0
    for side_data in stream.get("side_data_list") or []:
        if "rotation" in side_data:
            try:
                rotation = int(float(side_data["rotation"]))
            except (TypeError, ValueError):
                rotation = 0
    tags = stream.get("tags") or {}
    if not rotation and "rotate" in tags:
        try:
            rotation = int(float(tags["rotate"]))
        except (TypeError, ValueError):
            rotation = 0
    return rotation


def probe_media(path: Path, *, validate: bool = True) -> MediaInfo:
    if not path.exists() or path.stat().st_size == 0:
        raise MediaUnreadableError(
            "The uploaded file is empty or missing.",
            hint="Re-upload the video. If the upload was interrupted, try again.",
        )

    result = run_command(
        [
            settings.ffprobe_binary,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise MediaUnreadableError(
            "FFprobe could not read this file. It may be corrupt or not a video.",
            detail=result.stderr_tail,
            hint="Try re-exporting the file as MP4 (H.264/AAC) and upload again.",
        )
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise MediaUnreadableError("FFprobe returned malformed JSON.", detail=str(exc)) from exc

    streams = payload.get("streams") or []
    video_stream = next(
        (s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video_stream is None:
        raise UnsupportedMediaError(
            "No video stream found in this file.",
            hint="Upload a video file (MP4, MOV, MKV, WEBM). Audio-only files cannot be clipped visually.",
        )

    fmt = payload.get("format") or {}
    duration_raw = fmt.get("duration") or video_stream.get("duration")
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise MediaUnreadableError(
            "Could not determine video duration.",
            hint="The file may be truncated. Re-export it and try again.",
        )

    size_bytes = path.stat().st_size
    rotation = _rotation_from_stream(video_stream)
    width = int(video_stream.get("width") or 0) or None
    height = int(video_stream.get("height") or 0) or None
    if rotation % 180 == 90 and width and height:
        width, height = height, width

    info = MediaInfo(
        duration=round(duration, 3),
        width=width,
        height=height,
        fps=_parse_fps(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")),
        video_codec=video_stream.get("codec_name"),
        audio_codec=audio_stream.get("codec_name") if audio_stream else None,
        audio_channels=audio_stream.get("channels") if audio_stream else None,
        sample_rate=int(audio_stream.get("sample_rate")) if audio_stream and audio_stream.get("sample_rate") else None,
        has_audio=audio_stream is not None,
        size_bytes=size_bytes,
        format_name=fmt.get("format_name"),
        rotation=rotation,
        raw=payload,
    )
    if validate:
        validate_media(info)
    return info


def validate_media(info: MediaInfo) -> None:
    if info.duration < settings.min_video_duration_sec:
        raise ValidationError(
            f"Video is too short ({info.duration:.1f}s). Minimum is {settings.min_video_duration_sec}s.",
            hint="Upload a longer video so there is something worth clipping.",
            code="VIDEO_TOO_SHORT",
        )
    if info.duration > settings.max_video_duration_sec:
        raise ValidationError(
            f"Video is too long ({info.duration / 60:.1f} min). Maximum is {settings.max_video_duration_sec / 60:.0f} min.",
            hint="Split the video or raise MAX_VIDEO_DURATION_SEC in the backend .env.",
            code="VIDEO_TOO_LONG",
        )
    if info.size_bytes > settings.max_upload_bytes:
        raise ValidationError(
            f"File exceeds the {settings.max_upload_mb} MB limit.",
            hint="Raise MAX_UPLOAD_MB in the backend .env or compress the video.",
            code="FILE_TOO_LARGE",
        )
    if not info.has_audio:
        raise ValidationError(
            "This video has no audio track, so there is nothing to transcribe or caption.",
            hint="Upload a video with speech, or add an audio track first.",
            code="NO_AUDIO",
        )
    if not info.width or not info.height:
        raise MediaUnreadableError("Video dimensions could not be read.", code="INVALID_DIMENSIONS")


def check_disk_space(required_bytes: int, directory: Path | None = None) -> None:
    target = directory or settings.storage_path
    target.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(target).free
    margin = settings.disk_safety_margin_mb * 1024**2
    total_needed = required_bytes + margin
    if free < total_needed:
        raise DiskSpaceError(
            f"Not enough disk space. Need {total_needed / 1024**3:.1f} GB "
            f"({required_bytes / 1024**3:.1f} GB for the render plus "
            f"{settings.disk_safety_margin_mb} MB headroom), "
            f"only {free / 1024**3:.1f} GB free.",
            hint="Free up space or point STORAGE_ROOT at a larger drive.",
        )


def generate_source_thumbnail(video_path: Path, output_path: Path, at_seconds: float | None = None) -> Path | None:
    """Extract a representative frame from the source video."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = at_seconds
    if timestamp is None:
        try:
            timestamp = max(0.5, probe_media(video_path).duration * 0.12)
        except Exception:
            timestamp = 1.0
    result = run_command(
        [
            settings.ffmpeg_binary,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            "scale=640:-2",
            "-q:v",
            "3",
            str(output_path),
        ],
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not output_path.exists():
        logger.warning("Source thumbnail generation failed: %s", result.stderr_tail)
        return None
    return output_path
