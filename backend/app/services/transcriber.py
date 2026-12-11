"""Speech transcription with faster-whisper.

The pipeline stores word-level timestamps whenever the model provides them. If
faster-whisper (or its CTranslate2 runtime) is unavailable the job fails with a
setup hint instead of fabricating a transcript.
"""

from __future__ import annotations

import gc
import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.config import settings
from app.core.exceptions import AppError, TranscriptionError
from app.core.logging import get_logger
from app.core.progress import ProgressReporter

logger = get_logger("services.transcriber")

_MODEL_CACHE: dict[tuple[str, str, str], Any] = {}
_MODEL_LOCK = threading.Lock()


@dataclass
class TranscriptionResult:
    language: str | None
    language_probability: float | None
    duration: float
    segments: list[dict[str, Any]]
    words: list[dict[str, Any]]
    model: str
    device: str
    compute_type: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "language_probability": self.language_probability,
            "duration": self.duration,
            "model": self.model,
            "device": self.device,
            "compute_type": self.compute_type,
            "segments": self.segments,
            "words": self.words,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TranscriptionResult":
        return cls(
            language=payload.get("language"),
            language_probability=payload.get("language_probability"),
            duration=float(payload.get("duration") or 0.0),
            segments=list(payload.get("segments") or []),
            words=list(payload.get("words") or []),
            model=str(payload.get("model") or settings.whisper_model),
            device=str(payload.get("device") or "cpu"),
            compute_type=str(payload.get("compute_type") or "int8"),
        )


# A transcript is only reusable when the same media bytes were decoded with
# the same ASR settings. Bump this whenever VAD/word-timestamp behaviour changes.
_TRANSCRIPT_CACHE_VERSION = 2
_CUDA_UNAVAILABLE = False


def _cuda_marker_path() -> Path:
    return settings.storage_path / "cuda-unavailable.json"


def is_cuda_unavailable() -> bool:
    """Remember a CUDA runtime that has already failed in this environment."""

    global _CUDA_UNAVAILABLE
    if _CUDA_UNAVAILABLE:
        return True
    try:
        return _cuda_marker_path().exists()
    except OSError:
        return False


def mark_cuda_unavailable() -> None:
    """Avoid repeating a full-file CUDA attempt when the runtime is broken."""

    global _CUDA_UNAVAILABLE
    _CUDA_UNAVAILABLE = True
    try:
        path = _cuda_marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"reason": "CUDA runtime failed during transcription"}', encoding="utf-8")
        logger.warning("CUDA marked unavailable for future transcription jobs (%s)", path)
    except OSError:  # pragma: no cover - storage is normally writable
        logger.debug("Could not persist CUDA availability marker", exc_info=True)


def _effective_language(language: str | None) -> str | None:
    return (language or settings.whisper_language or "").strip() or None


def _transcript_fingerprint(media_path: Path, *, language: str | None) -> dict[str, Any]:
    stat = media_path.stat()
    return {
        "version": _TRANSCRIPT_CACHE_VERSION,
        "media": str(media_path.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "model": settings.whisper_model,
        "beam_size": settings.whisper_beam_size,
        "language": _effective_language(language),
        "device": settings.whisper_device,
        "compute_type": settings.whisper_compute_type,
        "word_timestamps": True,
        "vad_min_silence_ms": 500,
        "condition_on_previous_text": False,
        "task": "transcribe",
    }


def transcript_cache_path(media_path: Path) -> Path:
    digest = hashlib.sha256(str(media_path.resolve()).encode("utf-8")).hexdigest()[:24]
    return settings.transcripts_dir / f"{digest}.asr-cache.json"


def load_cached_transcript(media_path: Path, *, language: str | None = None) -> TranscriptionResult | None:
    """Return a transcript only when its media and ASR fingerprint still match."""

    try:
        expected = _transcript_fingerprint(media_path, language=language)
    except OSError:
        return None
    try:
        payload = json.loads(transcript_cache_path(media_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if payload.get("fingerprint") != expected or not isinstance(payload.get("result"), dict):
        return None
    logger.info("Transcript cache hit for %s", media_path.name)
    return TranscriptionResult.from_dict(payload["result"])


def cache_transcript(
    result: TranscriptionResult,
    media_path: Path,
    *,
    language: str | None = None,
) -> Path:
    """Persist a fingerprinted transcript sidecar for later jobs."""

    path = transcript_cache_path(media_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = {
            "fingerprint": _transcript_fingerprint(media_path, language=language),
            "result": result.to_dict(),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:  # pragma: no cover - caching must never break transcription
        logger.debug("Could not write transcript cache for %s", media_path, exc_info=True)
    return path


def _import_whisper():
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception as exc:  # ImportError, DLL load failure, ...
        raise TranscriptionError(
            "faster-whisper is not available in this environment.",
            detail=str(exc),
            hint=(
                "Install it with `pip install faster-whisper`. On Windows, if CTranslate2 fails to load, "
                "install the Microsoft Visual C++ Redistributable 2019+ and retry."
            ),
        ) from exc
    return WhisperModel


def resolve_device(requested: str) -> tuple[str, str]:
    """Return (device, compute_type), falling back to CPU safely."""
    cpu_compute = "int8" if settings.whisper_compute_type == "auto" else settings.whisper_compute_type
    if requested == "cpu":
        return "cpu", cpu_compute
    if is_cuda_unavailable():
        if requested == "cuda":
            raise TranscriptionError(
                "WHISPER_DEVICE=cuda was requested, but CUDA previously failed on this machine.",
                hint="Use WHISPER_DEVICE=auto or cpu, or remove the CUDA marker from the storage directory after fixing the runtime.",
            )
        return "cpu", cpu_compute

    cuda_count = 0
    try:
        import ctranslate2  # type: ignore

        cuda_count = int(ctranslate2.get_cuda_device_count())
    except Exception as exc:  # pragma: no cover - depends on host
        logger.debug("CUDA probe failed: %s", exc)

    if requested == "cuda" and cuda_count == 0:
        raise TranscriptionError(
            "WHISPER_DEVICE=cuda was requested but no CUDA device is visible to CTranslate2.",
            hint="Set WHISPER_DEVICE=auto or cpu. Update your NVIDIA driver and CUDA runtime if you expect GPU support.",
        )

    if cuda_count > 0:
        compute = settings.whisper_compute_type
        if compute == "auto":
            compute = "float16"
        return "cuda", compute
    return "cpu", ("int8" if settings.whisper_compute_type == "auto" else settings.whisper_compute_type)


def load_model(
    device_override: str | None = None,
    compute_override: str | None = None,
) -> tuple[Any, str, str]:
    """Load (and cache) a Whisper model.

    Overrides are used by the automatic CPU fallback when the CUDA runtime is
    present but cannot actually execute (for example a missing cuBLAS DLL).
    """

    WhisperModel = _import_whisper()
    if device_override is not None:
        device = device_override
        compute_type = compute_override or ("int8" if device == "cpu" else settings.whisper_compute_type)
    else:
        device, compute_type = resolve_device(settings.whisper_device)
    key = (settings.whisper_model, device, compute_type)
    with _MODEL_LOCK:
        if key in _MODEL_CACHE:
            return _MODEL_CACHE[key], device, compute_type
        model_dir = settings.storage_path / "models"
        model_dir.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Loading whisper model=%s device=%s compute=%s (first run may download weights)",
            settings.whisper_model,
            device,
            compute_type,
        )
        try:
            model = WhisperModel(
                settings.whisper_model,
                device=device,
                compute_type=compute_type,
                download_root=str(model_dir),
                cpu_threads=4,
                num_workers=1,
            )
        except Exception as exc:
            raise TranscriptionError(
                f"Could not load whisper model '{settings.whisper_model}'.",
                detail=str(exc),
                hint=(
                    "Check the model name (tiny/base/small/medium/large-v3), internet access for the first download, "
                    "and available RAM/VRAM. Try WHISPER_MODEL=base and WHISPER_DEVICE=cpu."
                ),
            ) from exc
        _MODEL_CACHE[key] = model
        return model, device, compute_type


_CUDA_ERROR_MARKERS = (
    "cublas",
    "cudnn",
    "cuda",
    "cudaerror",
    "no kernel image",
    "device-side assert",
    "gpu",
)


def _looks_like_cuda_failure(exc: BaseException) -> bool:
    """True when the exception chain mentions a CUDA runtime/library problem."""

    parts: list[str] = []
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(str(current))
        detail = getattr(current, "detail", None)
        if detail:
            parts.append(str(detail))
        current = current.__cause__ or current.__context__
    haystack = " ".join(parts).lower()
    return any(marker in haystack for marker in _CUDA_ERROR_MARKERS)


def _decode_hint(exc: BaseException) -> str:
    if _looks_like_cuda_failure(exc):
        return (
            "The CUDA runtime could not execute transcription (often a missing cublas64_12.dll or cuDNN). "
            "Set WHISPER_DEVICE=cpu for reliable local transcription, install the NVIDIA CUDA 12 runtime, "
            "or keep WHISPER_DEVICE=auto so ClipForge can fall back to CPU automatically."
        )
    return "The audio may be corrupt or in an unusual format. Try re-encoding the video to MP4/AAC."


def _run_transcription(
    model: Any,
    audio_path: Path,
    *,
    language: str | None,
    duration_hint: float,
    progress: ProgressReporter | None,
    cancel_event: threading.Event | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any, float]:
    try:
        segments_iter, info = model.transcribe(
            str(audio_path),
            beam_size=settings.whisper_beam_size,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            condition_on_previous_text=False,
            language=language,
            task="transcribe",
        )
    except Exception as exc:
        raise TranscriptionError(
            "Transcription failed while starting the model.",
            detail=str(exc),
            hint=_decode_hint(exc),
        ) from exc

    total = max(float(getattr(info, "duration", 0) or duration_hint or 1.0), 1.0)
    if progress:
        progress.total = total

    segments: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    last_end = 0.0
    try:
        for index, segment in enumerate(segments_iter):
            if cancel_event is not None and cancel_event.is_set():
                raise AppError("Job cancelled during transcription.", code="CANCELLED")
            text = (segment.text or "").strip()
            if not text:
                continue
            segment_words: list[dict[str, Any]] = []
            for word in getattr(segment, "words", None) or []:
                word_text = (word.word or "").strip()
                if not word_text:
                    continue
                entry = {
                    "start": round(float(word.start), 3),
                    "end": round(float(word.end), 3),
                    "word": word_text,
                    "probability": round(float(getattr(word, "probability", 0.0) or 0.0), 4),
                }
                segment_words.append(entry)
                words.append(entry)
            segments.append(
                {
                    "id": index,
                    "start": round(float(segment.start), 3),
                    "end": round(float(segment.end), 3),
                    "text": text,
                    "speaker": None,
                    "words": segment_words,
                }
            )
            last_end = float(segment.end)
            if progress:
                progress.update(min(last_end, total), message=f"Transcribed {last_end:.0f}s / {total:.0f}s")
    except AppError:
        raise
    except Exception as exc:
        raise TranscriptionError(
            "Transcription failed while decoding audio segments.",
            detail=str(exc),
            hint=_decode_hint(exc),
        ) from exc

    if not segments:
        raise TranscriptionError(
            "No speech was detected in this video.",
            hint=(
                "Check that the video has audible speech. You can lower VAD sensitivity by editing the worker, "
                "or upload a different file."
            ),
            code="NO_SPEECH",
        )

    return segments, words, info, total


def unload_model() -> None:
    """Drop cached Whisper models and release their native memory.

    The analysis pipeline runs Whisper and Ollama sequentially. On a 16 GB
    machine the 7B Ollama model cannot allocate its buffer while a Whisper model
    is still resident, so the worker calls this before highlight detection.
    """

    with _MODEL_LOCK:
        models = list(_MODEL_CACHE.values())
        _MODEL_CACHE.clear()
    if not models:
        return
    del models
    gc.collect()
    logger.info("Unloaded cached transcription model(s) to free memory")


def transcribe(
    audio_path: Path,
    *,
    duration_hint: float,
    progress: ProgressReporter | None = None,
    cancel_event: threading.Event | None = None,
    language: str | None = None,
) -> TranscriptionResult:
    if not audio_path.exists():
        raise TranscriptionError("Extracted audio file is missing.", code="AUDIO_MISSING")

    try:
        model, device, compute_type = load_model()
    except TranscriptionError as exc:
        # A runtime that cannot load its CUDA libraries will fail again for
        # every later job. Remember it so auto mode goes straight to CPU.
        if _looks_like_cuda_failure(exc):
            mark_cuda_unavailable()
        raise
    if progress:
        progress.check_cancelled()

    whisper_language = (language or settings.whisper_language or "").strip() or None

    try:
        segments, words, info, total = _run_transcription(
            model,
            audio_path,
            language=whisper_language,
            duration_hint=duration_hint,
            progress=progress,
            cancel_event=cancel_event,
        )
    except TranscriptionError as exc:
        # CUDA can be visible to CTranslate2 while the required DLLs (cuBLAS /
        # cuDNN) are missing. In auto mode, retry once on CPU instead of failing
        # the whole job. An explicit WHISPER_DEVICE=cuda still surfaces the error.
        can_fall_back = (
            device == "cuda"
            and settings.whisper_device == "auto"
            and _looks_like_cuda_failure(exc)
        )
        if not can_fall_back:
            raise
        logger.warning("CUDA transcription failed (%s); retrying on CPU (int8).", exc)
        mark_cuda_unavailable()
        if progress:
            progress.set_stage(
                "TRANSCRIBING",
                "CUDA runtime unavailable — retrying on CPU (int8)",
                total=max(duration_hint, 1.0),
            )
        model, device, compute_type = load_model(device_override="cpu", compute_override="int8")
        segments, words, info, total = _run_transcription(
            model,
            audio_path,
            language=whisper_language,
            duration_hint=duration_hint,
            progress=progress,
            cancel_event=cancel_event,
        )

    language_code = getattr(info, "language", None)
    language_probability = getattr(info, "language_probability", None)

    result = TranscriptionResult(
        language=language_code,
        language_probability=round(float(language_probability), 4) if language_probability is not None else None,
        duration=round(float(getattr(info, "duration", 0) or segments[-1]["end"]), 3),
        segments=segments,
        words=words,
        model=settings.whisper_model,
        device=device,
        compute_type=compute_type,
    )
    if progress:
        progress.update(total, message=f"Transcribed {len(segments)} segments")
    logger.info(
        "Transcribed %ss: %d segments, %d words, language=%s device=%s",
        result.duration,
        len(result.segments),
        len(result.words),
        result.language,
        result.device,
    )
    return result


def save_transcript(result: TranscriptionResult, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    return path
