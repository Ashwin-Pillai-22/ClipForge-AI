"""Mood detection schemas shared by the API, pipeline and caption engine.

The LLM is asked for a small structured object. Everything that reaches the
database or a render goes through these models, so a hallucinated mood, colour
or animation can never leak into an ASS file.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MoodId = Literal[
    "exciting",
    "funny",
    "dramatic",
    "inspirational",
    "educational",
    "angry",
    "sad",
    "conversational",
]

AnimationId = Literal["none", "fade", "scale", "bounce", "slide", "shake", "pop"]

MoodSource = Literal["llm", "heuristic", "manual"]

MOOD_IDS: tuple[str, ...] = (
    "exciting",
    "funny",
    "dramatic",
    "inspirational",
    "educational",
    "angry",
    "sad",
    "conversational",
)

ANIMATION_IDS: tuple[str, ...] = ("none", "fade", "scale", "bounce", "slide", "shake", "pop")

CAPTION_PRESET_IDS: tuple[str, ...] = ("modern_podcast", "minimal", "bold_viral", "cinematic")

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

_MOOD_ALIASES = {
    "hype": "exciting",
    "exciting": "exciting",
    "energetic": "exciting",
    "funny": "funny",
    "comedy": "funny",
    "humor": "funny",
    "humorous": "funny",
    "dramatic": "dramatic",
    "drama": "dramatic",
    "inspirational": "inspirational",
    "inspiration": "inspirational",
    "motivational": "inspirational",
    "educational": "educational",
    "education": "educational",
    "informative": "educational",
    "angry": "angry",
    "intense": "angry",
    "anger": "angry",
    "aggressive": "angry",
    "sad": "sad",
    "emotional": "sad",
    "melancholy": "sad",
    "conversational": "conversational",
    "podcast": "conversational",
    "casual": "conversational",
    "neutral": "conversational",
}

_ANIMATION_ALIASES = {
    "none": "none",
    "off": "none",
    "fade": "fade",
    "fade_in": "fade",
    "scale": "scale",
    "zoom": "scale",
    "bounce": "bounce",
    "slide": "slide",
    "shake": "shake",
    "pop": "pop",
}

DEFAULT_PALETTES: dict[str, dict[str, str]] = {
    "exciting": {"text": "#FFFFFF", "accent": "#FFD400", "outline": "#000000", "emphasis": "#FF7A00"},
    "funny": {"text": "#FFFFFF", "accent": "#22D3EE", "outline": "#111111", "emphasis": "#FDE047"},
    "dramatic": {"text": "#F4EBDD", "accent": "#E8B04B", "outline": "#1A1208", "emphasis": "#F59E0B"},
    "inspirational": {"text": "#FFFFFF", "accent": "#34D399", "outline": "#052E1B", "emphasis": "#A7F3D0"},
    "educational": {"text": "#F5F5F5", "accent": "#38BDF8", "outline": "#0B1220", "emphasis": "#BAE6FD"},
    "angry": {"text": "#FFFFFF", "accent": "#EF4444", "outline": "#000000", "emphasis": "#FCA5A5"},
    "sad": {"text": "#E5E7EB", "accent": "#A78BFA", "outline": "#111827", "emphasis": "#C4B5FD"},
    "conversational": {"text": "#FFFFFF", "accent": "#8B5CF6", "outline": "#000000", "emphasis": "#C4B5FD"},
}

DEFAULT_ANIMATIONS: dict[str, str] = {
    "exciting": "scale",
    "funny": "bounce",
    "dramatic": "fade",
    "inspirational": "slide",
    "educational": "fade",
    "angry": "shake",
    "sad": "fade",
    "conversational": "pop",
}

DEFAULT_STYLES: dict[str, str] = {
    "exciting": "bold_viral",
    "funny": "bold_viral",
    "dramatic": "cinematic",
    "inspirational": "modern_podcast",
    "educational": "minimal",
    "angry": "bold_viral",
    "sad": "cinematic",
    "conversational": "modern_podcast",
}


def normalize_mood(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _MOOD_ALIASES.get(text, "conversational")


def normalize_animation(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _ANIMATION_ALIASES.get(text, "pop")


def normalize_hex(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    if not text.startswith("#"):
        text = f"#{text}"
    return text.upper() if _HEX_RE.match(text) else fallback


def clean_emphasis(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [part.strip() for part in re.split(r"[,;]", value)]
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value if isinstance(value, list) else []:
        text = re.sub(r"^[\s\"'“”‘’.,;:!?()\[\]]+|[\s\"'“”‘’.,;:!?()\[\]]+$", "", str(item))
        text = re.sub(r"\s+", " ", text).strip()
        key = text.lower()
        if text and len(text) <= 60 and key not in seen:
            cleaned.append(text)
            seen.add(key)
    return cleaned[:8]


def _coerce_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.5
    if number > 1.0:
        number = number / 100.0
    return max(0.0, min(1.0, number))


class MoodPalette(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str = "#FFFFFF"
    accent: str = "#8B5CF6"
    outline: str = "#000000"
    emphasis: str = "#C4B5FD"

    @field_validator("text", "accent", "outline", "emphasis", mode="before")
    @classmethod
    def _valid_hex(cls, value: Any, info) -> str:
        fallback = DEFAULT_PALETTES["conversational"].get(info.field_name, "#FFFFFF")
        return normalize_hex(value, fallback)


class MoodResult(BaseModel):
    """Validated mood used by persistence, the API and the caption engine."""

    model_config = ConfigDict(extra="ignore")

    mood: MoodId = "conversational"
    secondary_mood: MoodId | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    recommended_style: str | None = None
    emphasis_words: list[str] = Field(default_factory=list)
    emphasis_phrases: list[str] = Field(default_factory=list)
    animation: AnimationId | None = None
    palette: MoodPalette | None = None
    reason: str = ""
    source: MoodSource = "heuristic"
    model: str | None = None
    prompt_version: str = ""
    fingerprint: str = ""
    detected_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @field_validator("mood", mode="before")
    @classmethod
    def _coerce_mood(cls, value: Any) -> str:
        return normalize_mood(value)

    @field_validator("secondary_mood", mode="before")
    @classmethod
    def _coerce_secondary(cls, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return normalize_mood(value)

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> float:
        return _coerce_confidence(value)

    @field_validator("animation", mode="before")
    @classmethod
    def _coerce_animation(cls, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return normalize_animation(value)

    @field_validator("recommended_style", mode="before")
    @classmethod
    def _coerce_style(cls, value: Any, info) -> str:
        text = str(value or "").strip().lower()
        if text in CAPTION_PRESET_IDS:
            return text
        return DEFAULT_STYLES.get(normalize_mood(info.data.get("mood")), "modern_podcast")

    @field_validator("emphasis_words", "emphasis_phrases", mode="before")
    @classmethod
    def _clean_emphasis(cls, value: Any) -> list[str]:
        return clean_emphasis(value)

    @field_validator("palette", mode="before")
    @classmethod
    def _coerce_palette(cls, value: Any, info) -> Any:
        if value is None or (isinstance(value, dict) and not value):
            return DEFAULT_PALETTES.get(normalize_mood(info.data.get("mood")), DEFAULT_PALETTES["conversational"])
        return value

    @field_validator("reason", mode="before")
    @classmethod
    def _coerce_reason(cls, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()[:400]

    def model_post_init(self, __context: Any) -> None:
        if self.secondary_mood == self.mood:
            self.secondary_mood = None
        # A mood always carries an animated caption package. The model may
        # return "none"; treat that as "use the mood default" so a detection
        # cannot silently disable animation. An explicit caption_animation
        # override in render settings still wins.
        if self.animation is None or self.animation == "none":
            self.animation = DEFAULT_ANIMATIONS[self.mood]
        if not self.recommended_style:
            self.recommended_style = DEFAULT_STYLES[self.mood]
        if self.palette is None:
            self.palette = MoodPalette(**DEFAULT_PALETTES[self.mood])


class MoodLLMItem(BaseModel):
    """Subset of fields the model is allowed to return for one clip."""

    model_config = ConfigDict(extra="ignore")

    id: int = 0
    mood: MoodId = "conversational"
    secondary_mood: MoodId | None = None
    confidence: float = 0.5
    recommended_style: str | None = None
    emphasis_words: list[str] = Field(default_factory=list)
    emphasis_phrases: list[str] = Field(default_factory=list)
    animation: AnimationId | None = None
    palette: MoodPalette | None = None
    reason: str = ""

    @field_validator("mood", mode="before")
    @classmethod
    def _coerce_mood(cls, value: Any) -> str:
        return normalize_mood(value)

    @field_validator("secondary_mood", mode="before")
    @classmethod
    def _coerce_secondary(cls, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return normalize_mood(value)

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> float:
        return _coerce_confidence(value)

    @field_validator("animation", mode="before")
    @classmethod
    def _coerce_animation(cls, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return normalize_animation(value)

    @field_validator("recommended_style", mode="before")
    @classmethod
    def _coerce_style(cls, value: Any, info) -> str:
        text = str(value or "").strip().lower()
        if text in CAPTION_PRESET_IDS:
            return text
        return DEFAULT_STYLES.get(normalize_mood(info.data.get("mood")), "modern_podcast")

    @field_validator("emphasis_words", "emphasis_phrases", mode="before")
    @classmethod
    def _clean_emphasis(cls, value: Any) -> list[str]:
        return clean_emphasis(value)

    @field_validator("palette", mode="before")
    @classmethod
    def _coerce_palette(cls, value: Any, info) -> Any:
        if value is None or (isinstance(value, dict) and not value):
            return DEFAULT_PALETTES.get(normalize_mood(info.data.get("mood")), DEFAULT_PALETTES["conversational"])
        return value

    @field_validator("reason", mode="before")
    @classmethod
    def _coerce_reason(cls, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()[:400]

    def to_result(
        self,
        *,
        source: MoodSource,
        model: str | None,
        prompt_version: str,
        fingerprint: str,
    ) -> MoodResult:
        return MoodResult(
            mood=self.mood,
            secondary_mood=self.secondary_mood,
            confidence=self.confidence,
            recommended_style=self.recommended_style,
            emphasis_words=self.emphasis_words,
            emphasis_phrases=self.emphasis_phrases,
            animation=self.animation,
            palette=self.palette,
            reason=self.reason,
            source=source,
            model=model,
            prompt_version=prompt_version,
            fingerprint=fingerprint,
        )


class MoodBatchResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    clips: list[MoodLLMItem] = Field(default_factory=list)


class MoodDetectRequest(BaseModel):
    force: bool = False
    mood: MoodId | None = None
