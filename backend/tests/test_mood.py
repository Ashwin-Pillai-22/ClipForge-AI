"""Mood detection: validation, heuristic fallback and cache freshness."""

from __future__ import annotations

import json

from app.schemas.mood import MoodResult
from app.services.llm.base import LLMResponse
from app.services.mood_detector import (
    detect_mood,
    detect_moods,
    heuristic_mood,
    manual_mood,
    mood_is_fresh,
    text_fingerprint,
)


class _HighlightOnlyProvider:
    """A provider that ignores the mood prompt and repeats highlight JSON."""

    name = "stub"
    model = "stub-model"

    def health(self) -> tuple[bool, str]:
        return True, "ready"

    def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
        payload = {
            "clips": [
                {
                    "start": 0.0,
                    "end": 4.0,
                    "title": "A moment",
                    "hook": "Here is the hook",
                }
            ]
        }
        return LLMResponse(text=json.dumps(payload), provider=self.name, model=self.model, latency_ms=1)


class _MoodProvider:
    name = "stub"
    model = "stub-mood-model"

    def health(self) -> tuple[bool, str]:
        return True, "ready"

    def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
        payload = {
            "clips": [
                {
                    "id": 1,
                    "mood": "funny",
                    "secondary_mood": "conversational",
                    "confidence": 0.82,
                    "recommended_style": "bold_viral",
                    "emphasis_words": ["hilarious"],
                    "emphasis_phrases": ["could not stop"],
                    "animation": "bounce",
                    "palette": {
                        "text": "#FFFFFF",
                        "accent": "#22D3EE",
                        "outline": "#111111",
                        "emphasis": "#FDE047",
                    },
                    "reason": "Playful punchline with a clear comedic beat.",
                }
            ]
        }
        return LLMResponse(text=json.dumps(payload), provider=self.name, model=self.model, latency_ms=1)


def test_heuristic_detects_high_energy_and_laughter():
    assert heuristic_mood("This is insane! We won! Unbelievable!").mood == "exciting"
    assert heuristic_mood("Haha that was hilarious lol", title="Comedy").mood == "funny"


def test_heuristic_is_deterministic_and_has_emphasis():
    first = heuristic_mood("Consistency beats intensity every single time.")
    second = heuristic_mood("Consistency beats intensity every single time.")
    assert first.mood == second.mood
    assert first.confidence == second.confidence
    assert first.emphasis_words


def test_manual_mood_is_deterministic_and_uses_preset():
    result = manual_mood("funny")
    assert result.mood == "funny"
    assert result.source == "manual"
    assert result.animation == "bounce"
    assert result.confidence == 1.0


def test_mood_result_normalizes_aliases_and_confidence():
    result = MoodResult(mood="HYPE", confidence=87, animation="zoom", palette={})
    assert result.mood == "exciting"
    assert result.confidence == 0.87
    assert result.animation == "scale"
    assert result.palette.accent == "#FFD400"


def test_mood_result_clamps_unknown_values_to_conversational():
    result = MoodResult(mood="not-a-real-mood", secondary_mood="also-fake")
    assert result.mood == "conversational"
    assert result.secondary_mood is None


def test_detect_moods_falls_back_when_provider_ignores_mood_prompt():
    result = detect_moods(["This is insane! We won!"], provider=_HighlightOnlyProvider(), titles=["Hype"])
    assert result.used_fallback is False  # the HTTP call succeeded; the content was rejected
    assert len(result.moods) == 1
    assert result.moods[0].source == "heuristic"


def test_detect_moods_accepts_valid_llm_payload():
    result = detect_moods(["That was hilarious, I could not stop laughing."], provider=_MoodProvider())
    assert result.moods[0].mood == "funny"
    assert result.moods[0].source == "llm"
    assert result.moods[0].animation == "bounce"
    assert result.moods[0].emphasis_words == ["hilarious"]


def test_detect_mood_returns_one_result_on_provider_error():
    class BrokenProvider:
        name = "broken"
        model = "broken-model"

        def health(self) -> tuple[bool, str]:
            return False, "down"

        def complete_json(self, *args: object, **kwargs: object) -> LLMResponse:
            raise RuntimeError("model crashed")

    result = detect_mood("I miss you... I am so sorry...", provider=BrokenProvider())
    assert result.source == "heuristic"
    assert result.mood in {"sad", "dramatic", "conversational"}


def test_mood_cache_is_fresh_only_for_the_same_text():
    text = "A calm explanation of the framework."
    fingerprint = text_fingerprint(text, "model-x")
    cached = MoodResult(mood="educational", fingerprint=fingerprint, model="model-x").model_dump()
    assert mood_is_fresh(cached, text) is True
    assert mood_is_fresh(cached, text + " And a new sentence.") is False
    assert mood_is_fresh({}, text) is False
