"""Audio extraction for transcription (16 kHz mono PCM WAV)."""

from __future__ import annotations

from pathlib import Path

from app.config import settings
from app.core.exceptions import AppError, NoAudioError
from app.core.logging import get_logger
from app.core.process import run_command

logger = get_logger("services.audio_extractor")


def extract_audio(video_path: Path, output_path: Path) -> Path:
    """Extract a normalized mono 16 kHz WAV suitable for faster-whisper."""
    if not video_path.exists():
        raise AppError("Source video is missing.", code="SOURCE_MISSING")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and output_path.stat().st_size > 1024:
        return output_path

    result = run_command(
        [
            settings.ffmpeg_binary,
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(output_path),
        ],
        timeout=max(300, settings.ffmpeg_timeout_sec // 4),
        check=False,
    )
    if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size < 1024:
        stderr = result.stderr_tail.lower()
        if "does not contain any stream" in stderr or "no audio" in stderr or "matches no streams" in stderr:
            raise NoAudioError(
                "No audio track could be extracted from this video.",
                hint="Upload a video that contains speech audio.",
            )
        raise AppError(
            "FFmpeg failed to extract audio.",
            detail=result.stderr_tail,
            hint="Verify the file plays in a media player, then retry. The log has the FFmpeg output.",
            code="AUDIO_EXTRACTION_FAILED",
        )
    logger.info("Extracted audio to %s (%.1f MB)", output_path.name, output_path.stat().st_size / 1024**2)
    return output_path
