"""Automatic small-model fallback when Ollama runs out of time or memory.

These tests never touch a real Ollama server: the primary provider is a stub and
the fallback provider class is monkeypatched, so only the decision logic in
``detect_moments`` is exercised.
"""

from __future__ import annotations

import json

import pytest

from app.config import settings
from app.core.exceptions import LLMError
from app.services.llm.base import LLMResponse
from app.services.moment_detector import _is_memory_or_timeout, detect_moments


SEGMENTS = [
    {"start": 0.0, "end": 2.0, "text": "Here is the moment that changes everything."},
    {"start": 2.0, "end": 4.0, "text": "We explain the idea in plain language."},
    {"start": 4.0, "end": 6.0, "text": "Then we land the payoff clearly."},
    {"start": 6.0, "end": 8.0, "text": "That is the whole story."},
]

VALID_PAYLOAD = {
    "clips": [
        {
            "start": 0.0,
            "end": 8.0,
            "title": "The moment that changes everything",
            "hook": "Here is the moment",
            "description": "A self-contained explanation with a clear payoff.",
            "category": "story",
            "reason": "Complete arc with a strong opening line.",
            "scores": {
                "hook": 82,
                "emotion": 64,
                "standalone": 88,
                "value": 70,
                "story": 90,
                "pacing": 72,
            },
        }
    ]
}


class _PrimaryProvider:
    """Primary provider that fails with a configurable error."""

    name = "ollama"
    model = "qwen2.5:3b"

    def __init__(self, error: LLMError):
        self.error = error
        self.calls = 0

    def health(self) -> tuple[bool, str]:
        return True, "stub primary"

    def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
        self.calls += 1
        raise self.error


class _FallbackProvider:
    """Stand-in for OllamaProvider(model=...) used by the fallback path."""

    name = "ollama"
    instances: list["_FallbackProvider"] = []

    def __init__(self, base_url: str | None = None, model: str | None = None):
        self.base_url = base_url
        self.model = model or settings.ollama_fallback_model
        self.calls = 0
        self.max_tokens: int | None = None
        _FallbackProvider.instances.append(self)

    def health(self) -> tuple[bool, str]:
        return True, "stub fallback"

    def complete_json(self, system_prompt: str, user_prompt: str, **kwargs: object) -> LLMResponse:
        self.calls += 1
        self.max_tokens = kwargs.get("max_tokens")  # type: ignore[assignment]
        return LLMResponse(
            text=json.dumps(VALID_PAYLOAD),
            provider=self.name,
            model=self.model,
            latency_ms=1,
        )


@pytest.fixture(autouse=True)
def _fallback_settings(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "ollama")
    monkeypatch.setattr(settings, "llm_fallback_on_timeout", True)
    monkeypatch.setattr(settings, "ollama_fallback_model", "qwen3:0.6b")
    monkeypatch.setattr(settings, "llm_max_tokens", 1234)
    _FallbackProvider.instances.clear()
    monkeypatch.setattr("app.services.llm.ollama.OllamaProvider", _FallbackProvider)
    yield


def test_detects_clip_with_primary_provider_only():
    class _OkProvider(_PrimaryProvider):
        def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
            self.calls += 1
            return LLMResponse(
                text=json.dumps(VALID_PAYLOAD), provider=self.name, model=self.model, latency_ms=1
            )

    provider = _OkProvider(LLMError("unused"))
    result = detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)

    assert provider.calls == 1
    assert result.model == "qwen2.5:3b"
    assert len(result.candidates) == 1
    assert _FallbackProvider.instances == []


def test_timeout_retries_chunk_with_fallback_model():
    provider = _PrimaryProvider(
        LLMError("Ollama timed out after 420s.", code="LLM_TIMEOUT")
    )

    result = detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)

    assert provider.calls == 1
    assert len(_FallbackProvider.instances) == 1
    fallback = _FallbackProvider.instances[0]
    assert fallback.model == "qwen3:0.6b"
    assert fallback.calls == 1
    assert fallback.max_tokens == 1234
    assert result.model == "qwen3:0.6b"
    assert result.provider == "ollama"
    assert len(result.candidates) == 1
    assert result.candidates[0]["title"].startswith("The moment")


@pytest.mark.parametrize(
    "error",
    [
        LLMError("Ollama ran out of memory.", detail="failed to allocate buffer", code="LLM_OOM"),
        LLMError("llama runner process has terminated"),
        LLMError("Insufficient memory for model", code="LLM_MEMORY"),
    ],
)
def test_memory_errors_also_trigger_fallback(error):
    provider = _PrimaryProvider(error)

    result = detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)

    assert len(_FallbackProvider.instances) == 1
    assert result.model == "qwen3:0.6b"


def test_non_retryable_error_is_raised_without_fallback():
    provider = _PrimaryProvider(
        LLMError("The language model did not return valid JSON.", code="LLM_INVALID_JSON")
    )

    with pytest.raises(LLMError) as excinfo:
        detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)

    assert excinfo.value.code == "LLM_INVALID_JSON"
    assert _FallbackProvider.instances == []


def test_fallback_disabled_keeps_original_error():
    settings.llm_fallback_on_timeout = False
    provider = _PrimaryProvider(LLMError("Ollama timed out after 420s.", code="LLM_TIMEOUT"))

    with pytest.raises(LLMError) as excinfo:
        detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)

    assert excinfo.value.code == "LLM_TIMEOUT"
    assert _FallbackProvider.instances == []


def test_failed_fallback_surfaces_original_error():
    class _FailingFallback(_FallbackProvider):
        def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
            self.calls += 1
            raise LLMError("Fallback model is not installed.", code="LLM_MODEL_MISSING")

    _FallbackProvider.instances.clear()
    original = LLMError("Ollama timed out after 420s.", code="LLM_TIMEOUT")
    provider = _PrimaryProvider(original)

    import app.services.llm.ollama as ollama_module

    monkey = pytest.MonkeyPatch()
    monkey.setattr(ollama_module, "OllamaProvider", _FailingFallback)
    try:
        with pytest.raises(LLMError) as excinfo:
            detect_moments(SEGMENTS, provider=provider, min_sec=10, max_sec=60)
    finally:
        monkey.undo()

    assert excinfo.value is original


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (LLMError("x", code="LLM_TIMEOUT"), True),
        (LLMError("x", detail="failed to allocate 4.0 GiB"), True),
        (LLMError("x", detail="llama runner process has terminated"), True),
        (LLMError("x", code="LLM_INVALID_JSON"), False),
        (LLMError("x", code="LLM_EMPTY_RESPONSE"), False),
    ],
)
def test_is_memory_or_timeout(error, expected):
    assert _is_memory_or_timeout(error) is expected
