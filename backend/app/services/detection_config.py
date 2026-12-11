"""Shared sensitivity profiles for live and recorded clip detection.

The historical configuration uses a numeric ``sensitivity`` value.  That value is
still honored, but callers can now also supply a human-friendly level.  The
helpers in this module keep the old numeric behavior intact while adding the
extra discovery budget used by Balanced/High sensitivity.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

SensitivityLevel = Literal["low", "balanced", "high"]
VALID_SENSITIVITY_LEVELS = ("low", "balanced", "high")


class ClipPotential(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(frozen=True)
class DetectionTuning:
    """Resolved detection parameters for one sensitivity level."""

    level: SensitivityLevel
    # Live detection
    min_signals: int
    min_events: int
    min_media_signals: int
    velocity_gate_adjustment: float
    score_adjustment: float
    keyword_score: float
    participants_score: float
    emoji_score: float
    # Recorded detection / ranking
    candidate_multiplier: float
    candidate_cap: int
    overlap_max: float
    min_duration_scale: float
    max_duration_scale: float
    rank_adjustment: float


_PROFILES: dict[SensitivityLevel, DetectionTuning] = {
    "low": DetectionTuning(
        level="low",
        min_signals=3,
        min_events=5,
        min_media_signals=2,
        velocity_gate_adjustment=15.0,
        score_adjustment=12.0,
        keyword_score=40.0,
        participants_score=35.0,
        emoji_score=35.0,
        candidate_multiplier=0.7,
        candidate_cap=3,
        overlap_max=0.45,
        min_duration_scale=1.0,
        max_duration_scale=1.0,
        rank_adjustment=-4.0,
    ),
    "balanced": DetectionTuning(
        level="balanced",
        min_signals=2,
        min_events=3,
        min_media_signals=1,
        velocity_gate_adjustment=0.0,
        score_adjustment=0.0,
        keyword_score=35.0,
        participants_score=30.0,
        emoji_score=30.0,
        candidate_multiplier=1.0,
        candidate_cap=5,
        overlap_max=0.55,
        min_duration_scale=0.8,
        max_duration_scale=1.25,
        rank_adjustment=0.0,
    ),
    "high": DetectionTuning(
        level="high",
        min_signals=1,
        min_events=1,
        min_media_signals=1,
        velocity_gate_adjustment=-22.0,
        score_adjustment=-18.0,
        keyword_score=25.0,
        participants_score=22.0,
        emoji_score=22.0,
        candidate_multiplier=2.0,
        candidate_cap=8,
        overlap_max=0.68,
        min_duration_scale=0.55,
        max_duration_scale=1.6,
        rank_adjustment=4.0,
    ),
}


def normalize_sensitivity_level(value: Any, default: SensitivityLevel = "balanced") -> SensitivityLevel:
    """Accept legacy booleans/numbers, API strings and config dicts."""

    if isinstance(value, dict):
        # Callers sometimes forward a raw settings/config object instead of the
        # already-extracted level. Prefer the explicit level, then legacy number.
        if "sensitivity_level" in value:
            return normalize_sensitivity_level(value.get("sensitivity_level"), default)
        if "sensitivity" in value:
            return normalize_sensitivity_level(value.get("sensitivity"), default)
        return default
    if isinstance(value, str):
        normalized = value.strip().lower()
        aliases = {
            "strict": "low",
            "conservative": "low",
            "default": "balanced",
            "medium": "balanced",
            "normal": "balanced",
            "aggressive": "high",
            "maximum": "high",
            "max": "high",
        }
        candidate = aliases.get(normalized, normalized)
        if candidate in VALID_SENSITIVITY_LEVELS:
            return candidate  # type: ignore[return-value]
        return default
    if isinstance(value, bool):
        return "high" if value else "low"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value >= 0.75:
            return "high"
        if value <= 0.25:
            return "low"
        return "balanced"
    return default


def resolve_sensitivity_level(
    explicit_level: Any = None,
    numeric_sensitivity: Any = None,
    default: SensitivityLevel = "balanced",
) -> SensitivityLevel:
    """Prefer an explicit level; otherwise infer one from the legacy number."""

    if explicit_level is not None:
        return normalize_sensitivity_level(explicit_level, default)
    if numeric_sensitivity is not None:
        return normalize_sensitivity_level(numeric_sensitivity, default)
    return default


def tuning_for(level: SensitivityLevel | str | None) -> DetectionTuning:
    resolved = normalize_sensitivity_level(level) if level is not None else "balanced"
    return _PROFILES[resolved]


def legacy_numeric_adjustment(sensitivity: float) -> tuple[float, float]:
    """Return (threshold_shift, velocity_gate_shift) for legacy behavior."""

    # Existing releases interpret 0.5 as neutral and shift by at most 10 points.
    normalized = max(0.0, min(1.0, float(sensitivity)))
    centered = (normalized - 0.5) * 2.0
    # Original behavior: stricter sensitivity raises the score threshold but
    # lowers the required chat velocity gate (and vice versa).
    return -10.0 * centered, -10.0 * centered


def effective_live_threshold(level: SensitivityLevel | str, base_min_score: float, sensitivity: float) -> float:
    legacy_shift, _ = legacy_numeric_adjustment(sensitivity)
    return max(5.0, min(98.0, base_min_score + legacy_shift + tuning_for(level).score_adjustment))


def effective_live_velocity_gate(level: SensitivityLevel | str, base_gate: float, sensitivity: float) -> float:
    _, legacy_shift = legacy_numeric_adjustment(sensitivity)
    return max(5.0, min(100.0, base_gate + legacy_shift + tuning_for(level).velocity_gate_adjustment))


def classify_potential(
    score: float,
    *,
    threshold: float = 65.0,
    signal_count: int = 1,
    confidence: float = 1.0,
) -> ClipPotential:
    """Label a discovered moment without hiding lower-potential candidates."""

    score = float(score or 0.0)
    signal_count = max(0, int(signal_count or 0))
    confidence = max(0.0, min(1.0, float(confidence or 0.0)))
    adjusted = score + 2.5 * (signal_count - 2) + 4.0 * confidence
    if adjusted >= threshold + 15.0:
        return ClipPotential.HIGH
    if adjusted >= threshold - 12.0:
        return ClipPotential.MEDIUM
    return ClipPotential.LOW


def potential_value(potential: ClipPotential | str | None) -> str | None:
    if potential is None:
        return None
    return potential.value if isinstance(potential, ClipPotential) else str(potential).lower()
