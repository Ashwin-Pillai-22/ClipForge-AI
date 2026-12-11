"""LLM provider interface."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.exceptions import LLMError


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    latency_ms: int
    raw: dict[str, Any] | None = None


class ChatProvider(Protocol):
    name: str

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.35,
        max_tokens: int = 4000,
    ) -> LLMResponse: ...

    def health(self) -> tuple[bool, str]: ...


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response.

    Handles fenced blocks, leading prose, and trailing commentary. Raises LLMError
    with a snippet when nothing parseable exists.
    """
    if not text or not text.strip():
        raise LLMError("The language model returned an empty response.", code="LLM_EMPTY_RESPONSE")

    candidates: list[str] = []
    stripped = text.strip()
    candidates.append(stripped)
    for match in _JSON_BLOCK_RE.finditer(text):
        candidates.append(match.group(1).strip())

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        candidates.append(stripped[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {"clips": parsed}
        except json.JSONDecodeError:
            continue

    raise LLMError(
        "The language model did not return valid JSON.",
        detail=text[:1200],
        hint=(
            "Try a model with stronger instruction following (for example qwen2.5:7b-instruct or "
            "llama3.1:8b), or lower LLM_TEMPERATURE."
        ),
        code="LLM_INVALID_JSON",
    )
