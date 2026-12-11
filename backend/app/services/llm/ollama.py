"""Ollama chat provider (local, default)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.config import settings
from app.core.exceptions import LLMError
from app.core.logging import get_logger
from app.services.llm.base import LLMResponse

logger = get_logger("services.llm.ollama")


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str | None = None, model: str | None = None):
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.ollama_model

    def health(self) -> tuple[bool, str]:
        try:
            response = httpx.get(f"{self.base_url}/api/tags", timeout=4.0)
            response.raise_for_status()
            models = [m.get("name", "") for m in response.json().get("models", [])]
            if not models:
                return False, "Ollama is running but has no models. Run `ollama pull qwen2.5:3b`."
            if self.model not in models and f"{self.model}:latest" not in models:
                return (
                    False,
                    f"Ollama is running but '{self.model}' is not installed. "
                    f"Run `ollama pull {self.model}`. Available: {', '.join(models[:6])}",
                )
            return True, f"Ollama ready with {self.model}"
        except Exception as exc:
            return (
                False,
                f"Ollama is not reachable at {self.base_url}. Start it with `ollama serve` ({exc}).",
            )

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.35,
        max_tokens: int = 4000,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "keep_alive": settings.ollama_keep_alive,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": settings.ollama_num_ctx,
                "top_p": 0.9,
                **({"num_gpu": settings.ollama_num_gpu} if settings.ollama_num_gpu >= 0 else {}),
            },
        }
        started = time.perf_counter()
        try:
            response = httpx.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=httpx.Timeout(settings.llm_timeout_sec, connect=10.0),
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            body = exc.response.text[:800] if exc.response is not None else ""
            raise LLMError(
                f"Ollama returned HTTP {exc.response.status_code if exc.response else '?'}.",
                detail=body,
                hint=f"Check that `{self.model}` exists (`ollama list`) and that the machine has enough memory.",
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"Ollama timed out after {settings.llm_timeout_sec}s.",
                hint=(
                    "Use a smaller model (e.g. `ollama pull qwen3:0.6b`), raise LLM_TIMEOUT_SEC, "
                    "or split the video into shorter projects."
                ),
                code="LLM_TIMEOUT",
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Could not reach Ollama at {self.base_url}.",
                detail=str(exc),
                hint="Start Ollama (`ollama serve`) and confirm OLLAMA_BASE_URL in backend/.env.",
            ) from exc

        message = (data.get("message") or {}).get("content") or ""
        latency_ms = int((time.perf_counter() - started) * 1000)
        if not message.strip():
            raise LLMError(
                "Ollama returned an empty message.",
                detail=str(data)[:800],
                hint="Try again, or switch to a different local model.",
            )
        logger.info("Ollama completion model=%s latency=%dms chars=%d", self.model, latency_ms, len(message))
        return LLMResponse(
            text=message,
            provider=self.name,
            model=self.model,
            latency_ms=latency_ms,
            raw={"eval_count": data.get("eval_count"), "done_reason": data.get("done_reason")},
        )
