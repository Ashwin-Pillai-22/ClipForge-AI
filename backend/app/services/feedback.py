"""Editorial feedback learning from approved/rejected/manual clips.

The profile is intentionally small and explainable. It nudges ranking rather
than replacing it, so a single early decision cannot permanently suppress a
category or duration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.db.models import Clip
from app.db.session import session_scope

_POSITIVE = {"APPROVED"}


@dataclass
class FeedbackProfile:
    approved: int = 0
    rejected: int = 0
    category_boost: dict[str, float] = field(default_factory=dict)
    duration_boost: dict[str, float] = field(default_factory=dict)
    dimension_bias: dict[str, float] = field(default_factory=dict)
    score_adjustment: float = 0.0

    @property
    def sample_count(self) -> int:
        return self.approved + self.rejected

    def duration_adjustment(self, duration: float) -> float:
        if not self.duration_boost:
            return 0.0
        key = _duration_bucket(duration)
        return float(self.duration_boost.get(key, 0.0))


def load_feedback_profile() -> FeedbackProfile:
    """Build a global profile from durable clip decisions."""

    rows: list[Clip] = []
    try:
        with session_scope() as db:
            rows = list(
                db.execute(
                    select(Clip).where(Clip.status.in_(["APPROVED", "REJECTED"]))
                ).scalars().all()
            )
    except Exception:  # pragma: no cover - feedback is best-effort
        return FeedbackProfile()

    profile = FeedbackProfile()
    positives: list[Clip] = []
    negatives: list[Clip] = []
    for row in rows:
        if row.status in _POSITIVE:
            profile.approved += 1
            positives.append(row)
        else:
            profile.rejected += 1
            negatives.append(row)
    if profile.sample_count < 3:
        return profile

    base_rate = (profile.approved + 1.0) / (profile.sample_count + 2.0)
    profile.category_boost = _group_odds(positives, negatives, lambda row: str(row.category or "other"), base_rate)
    profile.duration_boost = _group_odds(
        positives, negatives, lambda row: _duration_bucket(float(row.duration or 0.0)), base_rate
    )
    profile.dimension_bias = _dimension_bias(positives, negatives)
    # A healthy approval history slightly rewards discovery; a mostly rejected
    # history tightens the estimate instead of hiding candidates.
    profile.score_adjustment = max(-4.0, min(4.0, (base_rate - 0.5) * 12.0))
    return profile


def _duration_bucket(duration: float) -> str:
    for upper in (15, 25, 35, 45, 60, 90):
        if duration <= upper:
            return f"<= {upper}"
    return "> 90"


def _group_odds(
    positives: list[Clip],
    negatives: list[Clip],
    key_fn,
    base_rate: float,
) -> dict[str, float]:
    groups: dict[str, list[int]] = {}
    for row in positives:
        groups.setdefault(key_fn(row), [0, 0])[0] += 1
    for row in negatives:
        groups.setdefault(key_fn(row), [0, 0])[1] += 1
    result: dict[str, float] = {}
    for key, (positive, negative) in groups.items():
        rate = (positive + 1.0) / (positive + negative + 2.0)
        confidence = min(1.0, (positive + negative) / 5.0)
        result[key] = round(max(-8.0, min(8.0, (rate - base_rate) * 25.0 * confidence)), 2)
    return result


def _dimension_bias(positives: list[Clip], negatives: list[Clip]) -> dict[str, float]:
    keys = ("hook", "emotion", "standalone", "value", "story", "pacing")
    result: dict[str, float] = {}
    for key in keys:
        pos = [float((row.scores_json or {}).get(key, 50.0)) for row in positives]
        neg = [float((row.scores_json or {}).get(key, 50.0)) for row in negatives]
        if not pos or not neg:
            continue
        delta = sum(pos) / len(pos) - sum(neg) / len(neg)
        result[key] = round(max(-6.0, min(6.0, delta * 0.18)), 2)
    return result
