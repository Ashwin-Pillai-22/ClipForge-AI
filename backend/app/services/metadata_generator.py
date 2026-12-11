"""Asynchronous upload-metadata generation.

Metadata generation runs in its own short-lived thread, never in the single-lane
job queue. That lets it overlap with FFmpeg rendering: the render worker starts a
generation when it reaches a clip, then immediately begins encoding.

Design notes:
* The existing Ollama provider, JSON extraction and Pydantic validation are
  reused. No new dependencies.
* A malformed response is repaired once. Transport/timeouts are not retried
  here; the caller surfaces the error and the UI offers an explicit retry.
* A content fingerprint (transcript + platform + model + prompt version) makes
  generation idempotent. Re-rendering a clip reuses fresh metadata instead of
  calling the model again.
* Only one metadata call runs at a time even when a batch render starts several
  clips, so a local GPU is not hit with concurrent Ollama requests.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from app.config import settings
from app.core.exceptions import LLMError
from app.core.logging import get_logger
from app.db.models import Clip, Project, utcnow
from app.db.session import session_scope
from app.schemas.metadata import (
    DEFAULT_METADATA_PLATFORM,
    MetadataDraft,
    MetadataPlatform,
    UploadMetadata,
)
from app.services.llm.base import ChatProvider, extract_json
from app.services.llm.factory import get_provider
from app.services.prompts import (
    METADATA_PROMPT_VERSION,
    METADATA_SYSTEM_PROMPT,
    build_metadata_prompt,
    build_metadata_repair_prompt,
)

logger = get_logger("services.metadata_generator")

_RETRYABLE_LLM_CODES = {"LLM_INVALID_JSON", "LLM_EMPTY_RESPONSE"}


def metadata_fingerprint(
    text: str,
    platform: str,
    model: str | None,
    prompt_version: str = METADATA_PROMPT_VERSION,
) -> str:
    """Stable identity for one transcript/platform/model combination."""
    payload = f"{prompt_version}|{platform}|{model or ''}|{' '.join(str(text or '').lower().split())}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def parse_metadata(raw: dict[str, Any] | None) -> UploadMetadata | None:
    if not raw:
        return None
    try:
        return UploadMetadata.model_validate(raw)
    except PydanticValidationError:
        return None


def metadata_is_fresh(
    cached: UploadMetadata | None,
    text: str,
    platform: str,
) -> bool:
    if cached is None or not cached.fingerprint:
        return False
    if cached.platform != platform:
        return False
    version = cached.prompt_version or METADATA_PROMPT_VERSION
    return cached.fingerprint == metadata_fingerprint(text, platform, cached.model, version)


def _validation_message(exc: Exception) -> str:
    if isinstance(exc, PydanticValidationError):
        parts: list[str] = []
        for error in exc.errors()[:6]:
            location = ".".join(str(part) for part in error.get("loc", ()))
            parts.append(f"{location}: {error.get('msg', 'invalid value')}")
        return "; ".join(parts) or str(exc)
    return getattr(exc, "message", None) or str(exc)


def _ensure_description_hashtags(description: str, hashtags: list[str]) -> str:
    """Guarantee the description ends with the generated hashtags.

    The prompt asks for this, but small local models sometimes move every tag
    into the dedicated hashtags field. Appending the missing ones keeps the
    copy-ready description correct without duplicating tags that are already
    present.
    """
    if not hashtags:
        return description
    lower = description.casefold()
    missing = [tag for tag in hashtags if tag.casefold() not in lower]
    if not missing:
        return description
    return f"{description.rstrip()}\n\n{' '.join(missing)}"


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, PydanticValidationError):
        return True
    if isinstance(exc, LLMError):
        return exc.code in _RETRYABLE_LLM_CODES
    return False


def generate_metadata(
    text: str,
    *,
    title: str,
    platform: MetadataPlatform,
    provider: ChatProvider,
    language: str | None = None,
    duration: float | None = None,
) -> UploadMetadata:
    """Generate and validate metadata for one clip.

    Raises :class:`LLMError` when the model cannot produce a valid object after
    one repair attempt. The rendered video is never touched by this function.
    """
    transcript = " ".join(str(text or "").split())
    if not transcript:
        raise LLMError(
            "This clip has no transcript to build metadata from.",
            hint="Run analysis again so the clip has transcript text.",
            code="TRANSCRIPT_MISSING",
        )

    model = str(getattr(provider, "model", "unknown"))
    fingerprint = metadata_fingerprint(transcript, platform, model)
    user_prompt = build_metadata_prompt(
        transcript=transcript,
        title=title,
        platform=platform,
        language=language,
        duration=duration,
    )
    started = time.perf_counter()
    previous_text = ""
    last_error: Exception | None = None

    for attempt in range(2):
        try:
            response = provider.complete_json(
                METADATA_SYSTEM_PROMPT,
                user_prompt,
                temperature=0.6 if attempt == 0 else 0.2,
                max_tokens=min(settings.llm_max_tokens, 2200),
            )
            previous_text = response.text
            raw = extract_json(response.text)
            draft = MetadataDraft.model_validate(raw)
            metadata = UploadMetadata(
                platform=platform,
                titles=draft.titles,
                selected_title=0,
                description=_ensure_description_hashtags(draft.description, draft.hashtags),
                tags=draft.tags,
                keywords=draft.keywords,
                hashtags=draft.hashtags,
                model=model,
                prompt_version=METADATA_PROMPT_VERSION,
                fingerprint=fingerprint,
                generated_at=utcnow(),
            )
            logger.info(
                "Metadata generated platform=%s model=%s titles=%d latency=%dms",
                platform,
                model,
                len(metadata.titles),
                int((time.perf_counter() - started) * 1000),
            )
            return metadata
        except (LLMError, PydanticValidationError) as exc:
            last_error = exc
            if attempt == 0 and _is_retryable(exc):
                logger.warning("Metadata response invalid (%s); requesting one repair", _validation_message(exc))
                user_prompt = build_metadata_repair_prompt(
                    error=_validation_message(exc),
                    previous=previous_text,
                    platform=platform,
                )
                continue
            break

    raise LLMError(
        "The language model could not produce valid upload metadata.",
        detail=_validation_message(last_error) if last_error else None,
        hint="Retry generation. If it keeps failing, try a model with stronger instruction following.",
        code="METADATA_GENERATION_FAILED",
    ) from last_error


class MetadataService:
    """Starts and tracks background metadata jobs outside the render queue."""

    def __init__(self) -> None:
        self._threads: dict[str, threading.Thread] = {}
        self._state_lock = threading.Lock()
        # Local models should not receive concurrent requests from a batch.
        self._generation_lock = threading.Lock()

    def _is_running(self, clip_id: str) -> bool:
        with self._state_lock:
            thread = self._threads.get(clip_id)
            return bool(thread and thread.is_alive())

    def start_for_clip(
        self,
        clip_id: str,
        *,
        force: bool = False,
        platform: MetadataPlatform | None = None,
    ) -> str:
        """Claim and launch generation for one clip.

        Returns ``started``, ``cached``, ``running`` or ``missing``.
        """
        target: MetadataPlatform = platform or DEFAULT_METADATA_PLATFORM
        transcript = ""
        with session_scope() as db:
            clip = db.get(Clip, clip_id)
            if clip is None:
                return "missing"
            target = platform or (clip.metadata_platform or DEFAULT_METADATA_PLATFORM)  # type: ignore[assignment]
            if target not in ("youtube_shorts", "instagram_reels", "tiktok"):
                target = DEFAULT_METADATA_PLATFORM
            transcript = clip.transcript or ""
            cached = parse_metadata(dict(clip.upload_metadata_json or {}))
            status = clip.metadata_status or "NONE"

            if not force and status == "COMPLETED" and metadata_is_fresh(cached, transcript, target):
                return "cached"
            if not force and status == "GENERATING":
                return "running"
            if self._is_running(clip_id):
                return "running"

            clip.metadata_status = "GENERATING"
            clip.metadata_error = None
            clip.metadata_platform = target

        thread = threading.Thread(
            target=self._run,
            args=(clip_id, target),
            name=f"metadata-{clip_id}",
            daemon=True,
        )
        with self._state_lock:
            self._threads[clip_id] = thread
        thread.start()
        return "started"

    def _run(self, clip_id: str, platform: MetadataPlatform) -> None:
        try:
            with session_scope() as db:
                clip = db.get(Clip, clip_id)
                if clip is None:
                    return
                transcript = clip.transcript or ""
                title = clip.title or ""
                duration = clip.duration
                project = db.get(Project, clip.project_id)
                language = project.language if project else None

            if not transcript.strip():
                self._fail(clip_id, "This clip has no transcript, so upload metadata cannot be generated.")
                return

            provider = get_provider()
            with self._generation_lock:
                metadata = generate_metadata(
                    transcript,
                    title=title,
                    platform=platform,
                    provider=provider,
                    language=language,
                    duration=duration,
                )

            with session_scope() as db:
                clip = db.get(Clip, clip_id)
                if clip is None:
                    return
                clip.upload_metadata_json = metadata.model_dump(mode="json")
                clip.metadata_status = "COMPLETED"
                clip.metadata_error = None
                clip.metadata_platform = metadata.platform
                clip.metadata_updated_at = utcnow()
        except Exception as exc:  # never let a metadata failure escape the thread
            logger.warning("Metadata generation failed for %s: %s", clip_id, exc)
            self._fail(clip_id, _validation_message(exc))
        finally:
            with self._state_lock:
                self._threads.pop(clip_id, None)

    def _fail(self, clip_id: str, message: str) -> None:
        try:
            with session_scope() as db:
                clip = db.get(Clip, clip_id)
                if clip is None:
                    return
                clip.metadata_status = "FAILED"
                clip.metadata_error = (message or "Metadata generation failed.")[:2000]
        except Exception:  # pragma: no cover - defensive
            logger.exception("Could not persist metadata failure for %s", clip_id)

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._state_lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout=timeout)


_service: MetadataService | None = None
_service_lock = threading.Lock()


def get_metadata_service() -> MetadataService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = MetadataService()
    return _service


def recover_interrupted_metadata() -> int:
    """Mark generations left in ``GENERATING`` by a crash as retryable."""
    from sqlalchemy import select

    with session_scope() as db:
        rows = db.execute(select(Clip).where(Clip.metadata_status == "GENERATING")).scalars().all()
        for clip in rows:
            clip.metadata_status = "FAILED"
            clip.metadata_error = "Metadata generation was interrupted by a backend restart. Retry generation."
        return len(rows)
