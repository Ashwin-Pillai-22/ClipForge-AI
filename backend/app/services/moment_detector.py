"""LLM-driven highlight detection over overlapping transcript chunks."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError as PydanticValidationError, field_validator

from app.config import settings
from app.core.exceptions import LLMError
from app.core.logging import get_logger
from app.core.progress import ProgressReporter
from app.services.detection_config import resolve_sensitivity_level, tuning_for
from app.services.llm.base import ChatProvider, extract_json
from app.services.media_signals import MediaSignalProfile
from app.services.prompts import PROMPT_VERSION, REPAIR_PROMPT, SYSTEM_PROMPT, build_chunk_prompt

logger = get_logger("services.moment_detector")


class LLMScores(BaseModel):
    model_config = ConfigDict(extra="ignore")

    hook: float = 50
    emotion: float = 50
    standalone: float = 50
    value: float = 50
    story: float = 50
    pacing: float = 50

    @field_validator("*", mode="before")
    @classmethod
    def _clamp(cls, value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 50.0
        return max(0.0, min(100.0, number))


class LLMClip(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start: float
    end: float
    title: str = ""
    hook: str = ""
    description: str = ""
    category: str = "insight"
    reason: str = ""
    opening_line: str = ""
    closing_line: str = ""
    potential: str = "medium"
    media_signals: dict[str, float] = Field(default_factory=dict)
    scores: LLMScores = Field(default_factory=LLMScores)
    moment_type: str = ""
    setup_start: float | None = None
    payoff_at: float | None = None
    timing_reason: str = ""
    signal_confidence: float = 0.5

    @field_validator("start", "end", "setup_start", "payoff_at", mode="before")
    @classmethod
    def _coerce_float(cls, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip().rstrip("s")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("timestamp must be numeric seconds") from exc

    @field_validator("signal_confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.5

    @field_validator("title", "hook", "description", "reason", "opening_line", "closing_line", "moment_type", "timing_reason", mode="before")
    @classmethod
    def _coerce_text(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()

    @field_validator("category", mode="before")
    @classmethod
    def _coerce_category(cls, value: Any) -> str:
        return "insight" if value is None else str(value).strip().lower()[:60]

    @field_validator("potential", mode="before")
    @classmethod
    def _coerce_potential(cls, value: Any) -> str:
        normalized = str(value or "").strip().lower()
        return normalized if normalized in {"high", "medium", "low"} else "medium"

    @field_validator("media_signals", mode="before")
    @classmethod
    def _coerce_media_signals(cls, value: Any) -> dict[str, float]:
        if not isinstance(value, dict):
            return {}
        result: dict[str, float] = {}
        for key, item in value.items():
            try:
                result[str(key)] = max(0.0, min(1.0, float(item)))
            except (TypeError, ValueError):
                continue
        return result


class LLMResponseModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    clips: list[LLMClip] = Field(default_factory=list)


@dataclass
class TranscriptChunk:
    index: int
    start: float
    end: float
    segments: list[dict[str, Any]]
    context_segments: list[dict[str, Any]] = field(default_factory=list)
    following_segments: list[dict[str, Any]] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(s.get("text", "")) for s in self.segments)


@dataclass
class DetectionResult:
    candidates: list[dict[str, Any]]
    chunks: int
    provider: str
    model: str
    prompt_version: str = PROMPT_VERSION


def _line(segment: dict[str, Any]) -> str:
    text = str(segment.get("text", "")).replace("\n", " ").strip()
    return f"[{float(segment['start']):.1f}-{float(segment['end']):.1f}] {text}"


def build_chunks(
    segments: list[dict[str, Any]],
    *,
    max_chars: int | None = None,
    max_seconds: float | None = None,
    overlap_seconds: float | None = None,
) -> list[TranscriptChunk]:
    """Group transcript segments into LLM-sized chunks with leading context."""
    max_chars = max_chars or settings.llm_chunk_chars
    max_seconds = max_seconds or settings.llm_chunk_seconds
    overlap_seconds = settings.llm_chunk_overlap_sec if overlap_seconds is None else overlap_seconds

    chunks: list[TranscriptChunk] = []
    current: list[dict[str, Any]] = []
    chars = 0

    def flush() -> None:
        nonlocal current, chars
        if not current:
            return
        chunk_start = float(current[0]["start"])
        chunk_end = float(current[-1]["end"])
        context = [
            seg
            for seg in segments
            if chunk_start - overlap_seconds <= float(seg["end"]) < chunk_start
        ]
        following = [
            seg
            for seg in segments
            if chunk_end <= float(seg["start"]) <= chunk_end + max(20.0, overlap_seconds * 3)
        ]
        chunks.append(
            TranscriptChunk(
                index=len(chunks),
                start=chunk_start,
                end=chunk_end,
                segments=list(current),
                context_segments=context[-80:],
                following_segments=following[:40],
            )
        )
        current = []
        chars = 0

    for segment in segments:
        text_len = len(str(segment.get("text", ""))) + 24
        duration_span = float(segment["end"]) - float(current[0]["start"]) if current else 0.0
        if current and (chars + text_len > max_chars or duration_span > max_seconds):
            flush()
        current.append(segment)
        chars += text_len
    flush()
    return chunks


def _validate_response(raw: dict[str, Any]) -> LLMResponseModel:
    try:
        return LLMResponseModel.model_validate(raw)
    except PydanticValidationError as exc:
        raise LLMError(
            "The model response did not match the clip schema.",
            detail=str(exc)[:1500],
            code="LLM_SCHEMA_ERROR",
        ) from exc


def _is_memory_or_timeout(error: LLMError) -> bool:
    """Detect the failures a smaller model can realistically recover from."""
    if error.code == "LLM_TIMEOUT":
        return True
    detail = error.detail if isinstance(error.detail, str) else str(error.detail or "")
    haystack = f"{error.message} {detail}".lower()
    return any(
        token in haystack
        for token in (
            "timed out",
            "out of memory",
            "failed to allocate",
            "llama runner process has terminated",
            "insufficient memory",
        )
    )


def _filter_candidate(
    clip: LLMClip,
    chunk: TranscriptChunk,
    min_sec: float,
    max_sec: float,
    *,
    tuning,
    media_profile: MediaSignalProfile | None = None,
) -> dict[str, Any] | None:
    start = max(chunk.start - 2.0, clip.start)
    end = min(chunk.end + 2.0, clip.end)
    duration = end - start
    min_allowed = max(5.0, min_sec * 0.35 * tuning.min_duration_scale)
    max_allowed = max_sec * 2.0 * tuning.max_duration_scale
    if duration < min_allowed:
        logger.debug(
            "Discarding recorded candidate: reason=too_short duration=%.1f min=%.1f chunk=%d",
            duration, min_allowed, chunk.index,
        )
        return None
    if duration > max_allowed:
        logger.debug(
            "Discarding recorded candidate: reason=too_long duration=%.1f max=%.1f chunk=%d",
            duration, max_allowed, chunk.index,
        )
        return None
    if not (clip.title or clip.hook or clip.reason):
        logger.debug("Discarding recorded candidate: reason=no_metadata chunk=%d", chunk.index)
        return None

    signals = dict(clip.media_signals or {})
    if media_profile is not None:
        measured = media_profile.signals_for(start, end)
        # Measured signals win over model guesses when both are present.
        signals.update(measured)
    before_text = " ".join(
        str(seg.get("text", "")).strip() for seg in chunk.context_segments[-20:]
    ).strip()
    after_text = " ".join(
        str(seg.get("text", "")).strip() for seg in chunk.following_segments[:20]
    ).strip()
    return {
        "start": round(start, 3),
        "end": round(end, 3),
        "duration": round(duration, 3),
        "title": clip.title[:280] or "Untitled moment",
        "hook": clip.hook[:480],
        "description": clip.description[:1200],
        "category": clip.category,
        "reason": clip.reason[:900],
        "opening_line": clip.opening_line[:600],
        "closing_line": clip.closing_line[:600],
        "potential": clip.potential,
        "media_signals": signals,
        "llm_scores": clip.scores.model_dump(),
        "moment_type": clip.moment_type[:60],
        "setup_start": clip.setup_start,
        "payoff_at": clip.payoff_at,
        "timing_reason": clip.timing_reason[:900],
        "signal_confidence": clip.signal_confidence,
        "context_transcript": before_text[:4000],
        "following_transcript": after_text[:4000],
        "chunk_index": chunk.index,
        "chunk_start": chunk.start,
        "chunk_end": chunk.end,
    }


def detect_moments(
    segments: list[dict[str, Any]],
    *,
    provider: ChatProvider,
    min_sec: float | None = None,
    max_sec: float | None = None,
    max_clips: int | None = None,
    style: str = "auto",
    user_prompt: str | None = None,
    language: str | None = None,
    sensitivity_level: str | None = None,
    media_profile: MediaSignalProfile | None = None,
    progress: ProgressReporter | None = None,
    cancel_event: threading.Event | None = None,
) -> DetectionResult:
    if not segments:
        raise LLMError("There is no transcript to analyze.", code="EMPTY_TRANSCRIPT")

    min_sec = min_sec or settings.target_clip_min_sec
    max_sec = max_sec or settings.target_clip_max_sec
    max_clips = max_clips or settings.max_candidates
    level = resolve_sensitivity_level(sensitivity_level or settings.detection_sensitivity, None, "balanced")
    tuning = tuning_for(level)

    chunks = build_chunks(segments)
    if not chunks:
        raise LLMError("Transcript could not be chunked for analysis.", code="CHUNK_FAILED")

    candidate_budget = max(1, min(60, int(max_clips * tuning.candidate_multiplier)))
    per_chunk = max(1, min(tuning.candidate_cap, -(-candidate_budget // len(chunks)) + 1))
    logger.info(
        "Recorded detection profile: level=%s chunks=%d budget=%d per_chunk=%d",
        level, len(chunks), candidate_budget, per_chunk,
    )
    candidates: list[dict[str, Any]] = []
    model_used = getattr(provider, "model", "unknown")
    fallback_provider: ChatProvider | None = None

    if progress:
        progress.set_stage("DETECTING_CLIPS", f"Analyzing {len(chunks)} transcript chunk(s)", total=len(chunks))

    for chunk in chunks:
        if cancel_event is not None and cancel_event.is_set():
            from app.core.exceptions import CancelledError

            raise CancelledError("Job cancelled during highlight detection.")

        transcript_lines = "\n".join(_line(s) for s in chunk.segments)
        context_lines = "\n".join(_line(s) for s in chunk.context_segments)
        following_lines = "\n".join(_line(s) for s in chunk.following_segments)
        signal_summary = ""
        if media_profile is not None:
            chunk_signals = media_profile.signals_for(chunk.start, chunk.end)
            if chunk_signals:
                signal_summary = ", ".join(
                    f"{key}={value:.2f}" for key, value in sorted(chunk_signals.items())
                )
        prompt = build_chunk_prompt(
            chunk_index=chunk.index,
            chunk_count=len(chunks),
            transcript_lines=transcript_lines,
            context_lines=context_lines,
            following_lines=following_lines,
            min_sec=min_sec,
            max_sec=max_sec,
            max_clips=per_chunk,
            style=style,
            user_prompt=user_prompt,
            language=language,
            signal_summary=signal_summary,
        )

        active_provider = fallback_provider or provider
        try:
            response = active_provider.complete_json(
                SYSTEM_PROMPT,
                prompt,
                temperature=settings.llm_temperature,
                max_tokens=settings.llm_max_tokens,
            )
        except LLMError as error:
            can_fallback = (
                fallback_provider is None
                and settings.llm_fallback_on_timeout
                and settings.llm_provider == "ollama"
                and bool(settings.ollama_fallback_model)
                and settings.ollama_fallback_model != getattr(provider, "model", "")
                and _is_memory_or_timeout(error)
            )
            if not can_fallback:
                raise
            from app.services.llm.ollama import OllamaProvider

            logger.warning(
                "Primary model failed (%s); retrying chunk %d with fallback model %s",
                error.message,
                chunk.index,
                settings.ollama_fallback_model,
            )
            fallback_provider = OllamaProvider(model=settings.ollama_fallback_model)
            model_used = fallback_provider.model
            if progress:
                progress.set_stage(
                    "DETECTING_CLIPS",
                    f"Retrying chunk {chunk.index + 1}/{len(chunks)} with {settings.ollama_fallback_model}",
                    total=len(chunks),
                )
                progress.update(chunk.index)
            try:
                response = fallback_provider.complete_json(
                    SYSTEM_PROMPT,
                    prompt,
                    temperature=settings.llm_temperature,
                    max_tokens=settings.llm_max_tokens,
                )
            except LLMError:
                raise error
        except Exception as exc:
            raise LLMError(
                "Highlight detection failed while calling the language model.",
                detail=str(exc),
                hint="Check that Ollama is running and the configured model is installed.",
            ) from exc

        try:
            parsed = _validate_response(extract_json(response.text))
        except LLMError as first_error:
            logger.warning("Repairing LLM response for chunk %d: %s", chunk.index, first_error.message)
            repair_prompt = REPAIR_PROMPT.format(error=first_error.detail or first_error.message, min_sec=min_sec, max_sec=max_sec)
            try:
                repaired = (fallback_provider or provider).complete_json(
                    SYSTEM_PROMPT,
                    f"{prompt}\n\n{repair_prompt}",
                    temperature=0.15,
                    max_tokens=settings.llm_max_tokens,
                )
                parsed = _validate_response(extract_json(repaired.text))
            except LLMError:
                raise first_error

        for clip in parsed.clips:
            filtered = _filter_candidate(
                clip, chunk, min_sec, max_sec, tuning=tuning, media_profile=media_profile
            )
            if filtered:
                candidates.append(filtered)

        if progress:
            progress.advance(1, message=f"Analyzed chunk {chunk.index + 1}/{len(chunks)}")

        logger.info(
            "Chunk %d/%d produced %d candidate(s) (running total %d)",
            chunk.index + 1,
            len(chunks),
            len(parsed.clips),
            len(candidates),
        )

    # Cross-chunk duplicate removal (same moment detected near a boundary).
    unique: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda c: c["start"]):
        duplicate = False
        for kept in unique:
            overlap = min(candidate["end"], kept["end"]) - max(candidate["start"], kept["start"])
            shorter = min(candidate["duration"], kept["duration"])
            if shorter > 0 and overlap / shorter > tuning.overlap_max:
                logger.debug(
                    "Discarding recorded candidate: reason=overlap chunk=%d start=%.1f kept_start=%.1f",
                    chunk.index, candidate["start"], kept["start"],
                )
                duplicate = True
                break
        if not duplicate:
            unique.append(candidate)

    return DetectionResult(
        candidates=unique,
        chunks=len(chunks),
        provider=getattr(provider, "name", "unknown"),
        model=str(model_used),
    )
