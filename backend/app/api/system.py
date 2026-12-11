"""System capabilities, fonts and background-music management."""

from __future__ import annotations

import importlib.util
import shutil
import threading
import time
from pathlib import Path

import aiofiles
from fastapi import APIRouter, Depends, File, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.config import settings
from app.core.exceptions import AppError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.process import run_command
from app.core.security import safe_child, sanitize_filename
from app.schemas.processing import (
    CapabilityStatus,
    LLMCapability,
    MusicListOut,
    MusicTrack,
    StorageCapability,
    SystemCapabilities,
    WhisperCapability,
)
from app.services.llm.factory import get_provider
from app.services.mood_detector import MOOD_DESCRIPTIONS, MOOD_LABELS
from app.services.subtitle_generator import CAPTION_ANIMATIONS, PRESETS, available_fonts

logger = get_logger("api.system")

router = APIRouter(prefix="/api/system", tags=["system"])

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}
MUSIC_MAX_BYTES = 200 * 1024 * 1024
MUSIC_CHUNK = 1024 * 1024

CAPTION_META = {
    "modern_podcast": ("Modern podcast", "White text with a violet word-by-word highlight"),
    "minimal": ("Minimal", "Small, clean captions with no pop animation"),
    "bold_viral": ("Bold viral", "Large uppercase captions with a yellow highlight"),
    "cinematic": ("Cinematic", "Serif captions with warm tones and wide spacing"),
}

_health_cache: tuple[float, bool, str] | None = None
_health_lock = threading.Lock()
_HEALTH_TTL = 15.0


def _binary_status(binary: str) -> CapabilityStatus:
    path = shutil.which(binary)
    if not path:
        return CapabilityStatus(
            available=False,
            detail=f"'{binary}' was not found on PATH.",
        )
    try:
        result = run_command([binary, "-version"], timeout=15, check=False)
        first_line = (result.stdout or result.stderr).splitlines()[0] if (result.stdout or result.stderr) else ""
    except Exception:
        first_line = path
    return CapabilityStatus(available=True, detail=first_line or path)


def _cached_llm_health() -> tuple[bool, str]:
    global _health_cache
    now = time.monotonic()
    with _health_lock:
        if _health_cache and now - _health_cache[0] < _HEALTH_TTL:
            return _health_cache[1], _health_cache[2]
    try:
        healthy, message = get_provider().health()
    except Exception as exc:  # pragma: no cover - defensive
        healthy, message = False, f"Health check failed: {exc}"
    with _health_lock:
        _health_cache = (now, healthy, message)
    return healthy, message


def _whisper_status() -> WhisperCapability:
    installed = importlib.util.find_spec("faster_whisper") is not None
    cuda_devices = 0
    try:
        import ctranslate2  # type: ignore

        cuda_devices = int(ctranslate2.get_cuda_device_count())
    except Exception:
        cuda_devices = 0

    device = "cpu"
    compute = "int8"
    detail = "faster-whisper is not installed."
    if installed:
        try:
            from app.services.transcriber import resolve_device

            device, compute = resolve_device(settings.whisper_device)
            detail = f"faster-whisper ready (device={device}, compute={compute})"
            if device == "cuda":
                detail += "; automatic CPU fallback if CUDA libraries are missing"
        except AppError as exc:
            detail = exc.message
        except Exception as exc:  # pragma: no cover - defensive
            detail = f"Could not resolve transcription device: {exc}"

    return WhisperCapability(
        installed=installed,
        model=settings.whisper_model,
        device=device,
        compute_type=compute,
        cuda_devices=cuda_devices,
        detail=detail,
    )


@router.get("/capabilities", response_model=SystemCapabilities)
def capabilities(db: Session = Depends(get_db)) -> SystemCapabilities:
    ffmpeg = _binary_status(settings.ffmpeg_binary)
    ffprobe = _binary_status(settings.ffprobe_binary)
    whisper = _whisper_status()
    healthy, message = _cached_llm_health()

    usage = shutil.disk_usage(settings.storage_path)
    storage = StorageCapability(root=str(settings.storage_path), free_bytes=usage.free, total_bytes=usage.total)

    hints: list[str] = []
    if not ffmpeg.available:
        hints.append("FFmpeg is missing. Install it and add its bin folder to PATH.")
    if not ffprobe.available:
        hints.append("FFprobe is missing. It ships with FFmpeg.")
    if not whisper.installed:
        hints.append("Install transcription with `pip install faster-whisper`.")
    if whisper.installed and whisper.cuda_devices == 0 and settings.whisper_device in {"auto", "cuda"}:
        hints.append(
            "CTranslate2 sees 0 CUDA devices, so transcription will run on CPU (int8). "
            "This is expected on many RTX laptops unless the CUDA runtime and cuDNN are installed."
        )
    if whisper.installed and whisper.cuda_devices > 0 and settings.whisper_device == "auto":
        hints.append(
            "CUDA is visible. If transcription reports a missing cublas64_12.dll, ClipForge retries on CPU "
            "automatically. Install the NVIDIA CUDA 12 runtime or set WHISPER_DEVICE=cpu to skip the attempt."
        )
    if not healthy:
        hints.append(message)
    if usage.free < 5 * 1024**3:
        hints.append("Less than 5 GB of storage is free. Rendering and exports may fail.")
    if settings.llm_provider == "openai" and not settings.openai_api_key:
        hints.append("LLM_PROVIDER=openai but OPENAI_API_KEY is empty.")
    if settings.llm_provider == "ollama" and settings.llm_fallback_on_timeout and settings.ollama_fallback_model:
        hints.append(
            f"If `{settings.ollama_model}` times out or runs out of memory, detection retries once with "
            f"`{settings.ollama_fallback_model}`. Pull it with `ollama pull {settings.ollama_fallback_model}`."
        )

    llm_message = message
    if settings.llm_provider == "ollama" and settings.ollama_fallback_model:
        llm_message = f"{message} · fallback {settings.ollama_fallback_model}"

    return SystemCapabilities(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        whisper=whisper,
        llm=LLMCapability(
            provider=settings.llm_provider,
            model=settings.ollama_model if settings.llm_provider == "ollama" else settings.openai_model,
            healthy=healthy,
            message=llm_message,
        ),
        storage=storage,
        caption_presets=[
            {
                "id": preset_id,
                "name": CAPTION_META.get(preset_id, (preset_id, ""))[0],
                "description": CAPTION_META.get(preset_id, ("", ""))[1],
            }
            for preset_id in PRESETS
        ],
        fonts=available_fonts(),
        moods=[
            {
                "id": mood_id,
                "name": MOOD_LABELS.get(mood_id, mood_id),
                "description": MOOD_DESCRIPTIONS.get(mood_id, ""),
            }
            for mood_id in MOOD_LABELS
        ],
        animations=list(CAPTION_ANIMATIONS),
        aspect_ratios=["9:16", "16:9", "1:1"],
        limits={
            "max_upload_mb": settings.max_upload_mb,
            "max_video_duration_sec": settings.max_video_duration_sec,
            "min_video_duration_sec": settings.min_video_duration_sec,
            "allowed_extensions": sorted(settings.extension_set),
            "target_clip_min_sec": settings.target_clip_min_sec,
            "target_clip_max_sec": settings.target_clip_max_sec,
            "max_candidates": settings.max_candidates,
            "render_fps": settings.render_fps,
            "render_crf": settings.render_crf,
            "render_preset": settings.render_preset,
            "render_sharpen": settings.render_sharpen,
            "preview_max_width": settings.preview_max_width,
        },
        setup_hints=hints,
    )


@router.get("/fonts", response_model=list[str])
def fonts() -> list[str]:
    return available_fonts()


@router.get("/music", response_model=MusicListOut)
def list_music() -> MusicListOut:
    settings.music_dir.mkdir(parents=True, exist_ok=True)
    items: list[MusicTrack] = []
    for path in sorted(settings.music_dir.iterdir(), key=lambda p: p.name.lower()):
        if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS:
            items.append(MusicTrack(name=path.name, size=path.stat().st_size))
    return MusicListOut(items=items)


@router.post("/music", response_model=MusicTrack, status_code=status.HTTP_201_CREATED)
async def upload_music(file: UploadFile = File(...)) -> MusicTrack:
    original = sanitize_filename(file.filename or "music.mp3", fallback="music.mp3")
    extension = Path(original).suffix.lower()
    if extension not in AUDIO_EXTENSIONS:
        raise ValidationError(
            f"Unsupported audio type '{extension or 'unknown'}'.",
            hint="Supported: " + ", ".join(sorted(AUDIO_EXTENSIONS)),
            code="UNSUPPORTED_AUDIO",
        )
    name = original
    destination = safe_child(settings.music_dir, name)
    if destination.exists():
        stem = destination.stem
        name = f"{stem}-{int(time.time())}{extension}"
        destination = safe_child(settings.music_dir, name)

    written = 0
    temp = destination.with_suffix(destination.suffix + ".part")
    try:
        async with aiofiles.open(temp, "wb") as handle:
            while True:
                chunk = await file.read(MUSIC_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > MUSIC_MAX_BYTES:
                    raise ValidationError(
                        "Music files must be smaller than 200 MB.",
                        code="FILE_TOO_LARGE",
                    )
                await handle.write(chunk)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    if written == 0:
        temp.unlink(missing_ok=True)
        raise ValidationError("The uploaded audio file was empty.", code="EMPTY_UPLOAD")

    temp.replace(destination)
    logger.info("Uploaded music track %s (%.1f MB)", name, written / 1024**2)
    return MusicTrack(name=name, size=written)


@router.delete("/music/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_music(name: str) -> None:
    path = safe_child(settings.music_dir, sanitize_filename(name, fallback=""))
    if not path.exists() or not path.is_file():
        raise NotFoundError("Music track not found.", code="MUSIC_NOT_FOUND")
    path.unlink(missing_ok=True)
    logger.info("Deleted music track %s", path.name)
