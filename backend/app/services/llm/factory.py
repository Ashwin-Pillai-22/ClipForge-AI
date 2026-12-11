"""LLM provider factory."""

from __future__ import annotations

from app.config import settings
from app.services.llm.base import ChatProvider
from app.services.llm.ollama import OllamaProvider
from app.services.llm.openai_compat import OpenAICompatibleProvider


def get_provider() -> ChatProvider:
    if settings.llm_provider == "openai":
        return OpenAICompatibleProvider()
    return OllamaProvider()
