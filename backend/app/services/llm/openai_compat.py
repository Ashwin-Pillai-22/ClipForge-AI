"""OpenAI-compatible chat provider (optional external API)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.config import settings
from app.core.exceptions import LLMError
from app.core.logging import get_logger
from app.services.llm.base import LLMResponse

logger = get_logger("services.llm.openai")


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(self, base_url: str | None = None, api_key: str | None = None, model: str | None = None):
        self.base_url = (base_url or settings.openai_base_url).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.openai_api_key
        self.model = model or settings.openai_model

    def health(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "OPENAI_API_KEY is not set. Add it to backend/.env or switch LLM_PROVIDER=ollama."
        return True, f"OpenAI-compatible endpoint configured ({self.model})"

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.35,
        max_tokens: int = 4000,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMError(
                "LLM_PROVIDER=openai but OPENAI_API_KEY is empty.",
                hint="Add OPENAI_API_KEY to backend/.env, or set LLM_PROVIDER=ollama to run fully locally.",
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        started = time.perf_counter()
        try:
            response = httpx.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                timeout=httpx.Timeout(settings.llm_timeout_sec, connect=15.0),
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            body = exc.response.text[:800] if exc.response is not None else ""
            raise LLMError(
                f"LLM API returned HTTP {exc.response.status_code if exc.response else '?'}.",
                detail=body,
                hint="Verify the API key, base URL and model name. Some providers do not support response_format=json_object.",
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"LLM API timed out after {settings.llm_timeout_sec}s.",
                hint="Raise LLM_TIMEOUT_SEC or use a faster model.",
                code="LLM_TIMEOUT",
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                "Could not reach the configured LLM API.",
                detail=str(exc),
                hint="Check OPENAI_BASE_URL and network connectivity.",
            ) from exc

        try:
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                "Unexpected response shape from the LLM API.",
                detail=str(data)[:800],
            ) from exc

        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info("OpenAI completion model=%s latency=%dms", self.model, latency_ms)
        return LLMResponse(
            text=content,
            provider=self.name,
            model=self.model,
            latency_ms=latency_ms,
            raw={"usage": data.get("usage")},
        )
