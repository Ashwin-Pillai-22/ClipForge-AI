"""Transparent clip scoring, boundary snapping and duplicate suppression.

The composite score is an *editorial estimate* built from six weighted
dimensions. It is not a prediction of views. The LLM supplies per-dimension
judgements; this module clamps them, blends in measurable signals, applies
penalties, and owns the final number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.core.logging import get_logger
from app.services.detection_config import (
    classify_potential,
    resolve_sensitivity_level,
    tuning_for,
)
from app.services.feedback import FeedbackProfile
from app.services.moment_intelligence import (
    evaluate_moment,
    refine_boundaries,
    semantic_similarity,
)

logger = get_logger("services.clip_ranker")

WEIGHTS: dict[str, float] = {
    "hook": 0.25,
    "emotion": 0.20,
    "standalone": 0.20,
    "value": 0.15,
    "story": 0.10,
    "pacing": 0.10,
}

DIMENSION_LABELS = {
    "hook": "Hook strength",
    "emotion": "Emotional engagement",
    "standalone": "Standalone context",
    "value": "Educational / entertainment value",
    "story": "Story completeness",
    "pacing": "Pacing & delivery",
}

_TOKEN_RE = re.compile(r"[a-z0-9']+")
_SENTENCE_END_RE = re.compile(r"[.!?…]['\")\]]?$")


@dataclass
class RankedClip:
    start: float
    end: float
    duration: float
    title: str
    hook: str
    description: str
    category: str
    reason: str
    transcript: str
    opening_line: str
    closing_line: str
    scores: dict[str, float]
    composite_score: float
    potential: str = "medium"
    media_signals: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    decision: dict[str, Any] = field(default_factory=dict)


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def snap_to_segment(
    start: float,
    end: float,
    segments: list[dict[str, Any]],
    tolerance: float = 2.5,
) -> tuple[float, float, list[str]]:
    """Snap timestamps to the nearest segment boundaries within tolerance."""
    warnings: list[str] = []
    if not segments:
        return start, end, warnings

    start_candidates = [s for s in segments if abs(float(s["start"]) - start) <= tolerance]
    if start_candidates:
        best_start = min(start_candidates, key=lambda s: abs(float(s["start"]) - start))
        if abs(float(best_start["start"]) - start) > 0.05:
            warnings.append("Start snapped to the nearest sentence boundary.")
        start = float(best_start["start"])
    else:
        warnings.append("Start does not align with a sentence boundary.")

    end_candidates = [s for s in segments if abs(float(s["end"]) - end) <= tolerance]
    if end_candidates:
        best_end = min(end_candidates, key=lambda s: abs(float(s["end"]) - end))
        if abs(float(best_end["end"]) - end) > 0.05:
            warnings.append("End snapped to the nearest sentence boundary.")
        end = float(best_end["end"])
    else:
        warnings.append("End does not align with a sentence boundary.")

    if end <= start:
        end = start + 1.0
        warnings.append("Invalid range corrected; review the clip boundaries.")
    return round(start, 3), round(end, 3), warnings


def transcript_for_range(segments: list[dict[str, Any]], start: float, end: float) -> str:
    parts = [
        str(seg.get("text", "")).strip()
        for seg in segments
        if float(seg["end"]) > start + 0.01 and float(seg["start"]) < end - 0.01
    ]
    return " ".join(part for part in parts if part).strip()


def words_for_range(segments: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for seg in segments:
        if float(seg["end"]) <= start or float(seg["start"]) >= end:
            continue
        for word in seg.get("words") or []:
            w_start = float(word.get("start", seg["start"]))
            if w_start >= start - 0.05 and w_start < end:
                words.append(word)
    return words


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _signal_boost(signals: dict[str, float] | None) -> tuple[float, int]:
    if not signals:
        return 0.0, 0
    values = [max(0.0, min(1.0, float(value))) for value in signals.values()]
    active = sum(1 for value in values if value >= 0.35)
    return max(values, default=0.0), active


def _pacing_signal(transcript: str, duration: float) -> float:
    words = _TOKEN_RE.findall(transcript.lower())
    if duration <= 0:
        return 50.0
    wpm = len(words) / (duration / 60.0)
    # Conversational short-form sweet spot ~140-190 wpm.
    if 140 <= wpm <= 190:
        return 88.0
    if 110 <= wpm < 140:
        return 72.0
    if 190 < wpm <= 230:
        return 74.0
    if 80 <= wpm < 110:
        return 58.0
    if wpm < 80:
        return 40.0
    return 52.0


def _sentence_completeness(transcript: str) -> float:
    stripped = transcript.strip()
    if not stripped:
        return 0.0
    score = 60.0
    if _SENTENCE_END_RE.search(stripped):
        score += 22
    if stripped[0].isupper() or stripped[0].isdigit():
        score += 10
    if len(stripped.split()) >= 25:
        score += 8
    return clamp(score)


def score_candidate(
    candidate: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    min_sec: float = 20.0,
    max_sec: float = 60.0,
    snap_tolerance: float = 2.5,
    sensitivity_level: str | None = None,
    feedback: FeedbackProfile | None = None,
    review: bool = True,
    reject_weak: bool = False,
) -> RankedClip | None:
    tuning = tuning_for(resolve_sensitivity_level(sensitivity_level or settings.detection_sensitivity, None, "balanced"))
    start, end, warnings = snap_to_segment(
        float(candidate["start"]), float(candidate["end"]), segments, tolerance=snap_tolerance
    )
    boundary_start, boundary_end, boundary_warnings = refine_boundaries(segments, start, end)
    if boundary_end - boundary_start >= 2.0:
        start, end = boundary_start, boundary_end
        warnings.extend(boundary_warnings)
    duration = round(end - start, 3)
    if duration <= 0:
        return None
    if duration > max_sec * 2.4 * tuning.max_duration_scale:
        logger.debug(
            "Discarding recorded ranked clip: reason=too_long duration=%.1f start=%.1f end=%.1f",
            duration, start, end,
        )
        return None
    if duration < max(4.0, min_sec * 0.30 * tuning.min_duration_scale):
        logger.debug(
            "Discarding recorded ranked clip: reason=too_short duration=%.1f start=%.1f end=%.1f",
            duration, start, end,
        )
        return None

    transcript = transcript_for_range(segments, start, end)
    if not transcript:
        return None

    evaluation = None
    if review:
        evaluation = evaluate_moment(
            {**candidate, "start": start, "end": end, "transcript": transcript},
            segments,
            sensitivity_level=resolve_sensitivity_level(
                sensitivity_level or settings.detection_sensitivity, None, "balanced"
            ),
        )
        if reject_weak and evaluation.recommendation == "reject":
            logger.debug(
                "Discarding recorded ranked clip: reason=%s overall=%.1f title=%s",
                ",".join(evaluation.rejection_reasons) or "weak_moment",
                evaluation.signals.get("overall", 0.0),
                candidate.get("title"),
            )
            return None

    llm_scores = candidate.get("llm_scores") or {}
    dims: dict[str, float] = {}
    for key in WEIGHTS:
        dims[key] = clamp(llm_scores.get(key, 50.0))

    # Blend measurable signals into the model's subjective judgements.
    dims["pacing"] = clamp(0.65 * dims["pacing"] + 0.35 * _pacing_signal(transcript, duration))
    dims["standalone"] = clamp(
        0.75 * dims["standalone"] + 0.25 * _sentence_completeness(transcript)
    )
    if candidate.get("hook"):
        dims["hook"] = clamp(dims["hook"] + 3)
    else:
        dims["hook"] = clamp(dims["hook"] - 8)

    media_signals = {
        str(key): max(0.0, min(1.0, float(value)))
        for key, value in (candidate.get("media_signals") or {}).items()
        if isinstance(value, (int, float))
    }
    signal_strength, active_signals = _signal_boost(media_signals)
    if signal_strength:
        dims["emotion"] = clamp(dims["emotion"] + signal_strength * 8.0 + active_signals * 1.5)
        dims["pacing"] = clamp(dims["pacing"] + signal_strength * 4.0)

    if evaluation is not None:
        for key, adjustment in evaluation.adjustments.items():
            if key in dims:
                dims[key] = clamp(dims[key] + adjustment)
        if evaluation.rejection_reasons:
            warnings.append("Review flags: " + ", ".join(evaluation.rejection_reasons))

    if feedback is not None:
        for key in WEIGHTS:
            if key in feedback.dimension_bias:
                dims[key] = clamp(dims[key] + float(feedback.dimension_bias[key]))

    penalties = 0.0
    if duration < min_sec:
        penalties += 12
        warnings.append(f"Shorter than the {min_sec:.0f}s target window.")
    elif duration > max_sec:
        penalties += 15
        warnings.append(f"Longer than the {max_sec:.0f}s target window.")
    if "Start does not align" in " ".join(warnings):
        penalties += 10
    if "End does not align" in " ".join(warnings):
        penalties += 10
    if not candidate.get("reason"):
        penalties += 3
    if evaluation is not None:
        penalties += evaluation.penalty

    composite = sum(dims[key] * weight for key, weight in WEIGHTS.items())
    composite += tuning.rank_adjustment
    if feedback is not None:
        category = str(candidate.get("category") or "other")
        composite += float(feedback.category_boost.get(category, 0.0))
        composite += feedback.duration_adjustment(duration)
        composite += feedback.score_adjustment
    composite = clamp(composite - penalties)
    dims["composite"] = round(composite, 1)
    dims = {key: round(value, 1) for key, value in dims.items()}

    potential = classify_potential(
        composite,
        threshold=65.0,
        signal_count=active_signals + sum(bool(candidate.get(key)) for key in ("hook", "reason", "description")),
        confidence=signal_strength,
    )
    title = (candidate.get("title") or "Untitled moment").strip()
    return RankedClip(
        start=start,
        end=end,
        duration=duration,
        title=title[:280],
        hook=(candidate.get("hook") or "").strip()[:480],
        description=(candidate.get("description") or "").strip()[:1200],
        category=(candidate.get("category") or "insight").strip()[:60],
        reason=(candidate.get("reason") or "").strip()[:900],
        transcript=transcript[:12000],
        opening_line=(candidate.get("opening_line") or transcript.split(".")[0]).strip()[:600],
        closing_line=(candidate.get("closing_line") or transcript.split(".")[-1]).strip()[:600],
        scores=dims,
        composite_score=round(composite, 1),
        potential=potential.value,
        media_signals=media_signals,
        warnings=warnings,
        raw=candidate,
        decision=evaluation.as_dict() if evaluation is not None else {},
    )


def rank_candidates_with_diagnostics(
    candidates: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    *,
    min_sec: float = 20.0,
    max_sec: float = 60.0,
    max_clips: int = 12,
    overlap_threshold: float | None = None,
    duplicate_threshold: float = 0.86,
    sensitivity_level: str | None = None,
    feedback: FeedbackProfile | None = None,
    review: bool = True,
    reject_weak: bool = False,
) -> tuple[list[RankedClip], list[dict[str, Any]]]:
    """Rank candidates and return an inspectable decision record for every input."""

    tuning = tuning_for(resolve_sensitivity_level(sensitivity_level or settings.detection_sensitivity, None, "balanced"))
    if overlap_threshold is None:
        overlap_threshold = tuning.overlap_max
    scored: list[RankedClip] = []
    diagnostics: list[dict[str, Any]] = []

    for index, candidate in enumerate(candidates):
        record: dict[str, Any] = {
            "index": index,
            "title": candidate.get("title") or "Untitled moment",
            "start": round(_number(candidate.get("start")), 3),
            "end": round(_number(candidate.get("end")), 3),
            "duration": round(_number(candidate.get("duration")), 3),
            "transcript_preview": str(candidate.get("transcript") or "")[:400],
            "category": candidate.get("category"),
            "decision": "reject",
            "reason": "",
            "final_score": None,
        }
        result = score_candidate(
            candidate,
            segments,
            min_sec=min_sec,
            max_sec=max_sec,
            sensitivity_level=sensitivity_level,
            feedback=feedback,
            review=review,
            reject_weak=reject_weak,
        )
        if result is None:
            record["reason"] = "duration_or_content_gate"
            if reject_weak:
                # Keep an inspectable reason for strict-stage rejections instead
                # of hiding them behind the generic duration/content gate.
                evaluation = evaluate_moment(candidate, segments, sensitivity_level=sensitivity_level)
                record["evaluation"] = evaluation.as_dict()
                record["reason"] = ",".join(evaluation.rejection_reasons) or "weak_moment"
            diagnostics.append(record)
            continue
        result.decision["candidate_index"] = index
        record.update(
            {
                "decision": "keep",
                "start": result.start,
                "end": result.end,
                "duration": result.duration,
                "final_score": result.composite_score,
                "reason": result.decision.get("summary") or result.reason[:240],
                "evaluation": result.decision,
                "scores": result.scores,
                "warnings": result.warnings,
            }
        )
        scored.append(result)
        diagnostics.append(record)

    scored.sort(key=lambda clip: clip.composite_score, reverse=True)
    diagnostics_by_clip: dict[int, dict[str, Any]] = {
        id(clip): diagnostics[int(clip.decision["candidate_index"])]
        for clip in scored
        if "candidate_index" in clip.decision
    }

    kept: list[RankedClip] = []
    for clip in scored:
        duplicate_reason: str | None = None
        replaced = False
        rejected = False
        for kept_index, other in enumerate(kept):
            overlap = min(clip.end, other.end) - max(clip.start, other.start)
            shorter = min(clip.duration, other.duration)
            if shorter > 0 and overlap / shorter > overlap_threshold:
                duplicate_reason = f"overlap_with:{other.title}"
            elif jaccard(clip.transcript, other.transcript) > duplicate_threshold:
                duplicate_reason = f"transcript_duplicate_of:{other.title}"
            elif (
                abs(clip.start - other.start) < 8.0
                and semantic_similarity(clip.transcript, other.transcript) >= 0.82
            ):
                duplicate_reason = f"semantic_duplicate_of:{other.title}"
            if duplicate_reason is None:
                continue

            # A near-duplicate that starts earlier wins within a small score
            # band. This makes duplicate selection deterministic without letting
            # incidental context bonuses decide which retelling survives.
            if clip.start < other.start and other.composite_score - clip.composite_score <= 2.0:
                logger.debug(
                    "Replacing ranked duplicate with earlier candidate: reason=%s kept=%s replaced=%s",
                    duplicate_reason, clip.title, other.title,
                )
                kept[kept_index] = clip
                other_record = diagnostics_by_clip.get(id(other))
                if other_record is not None:
                    other_record.update(
                        {
                            "decision": "reject",
                            "reason": duplicate_reason.replace(other.title, clip.title),
                        }
                    )
                replaced = True
            else:
                logger.debug("Discarding ranked clip: reason=%s title=%s", duplicate_reason, clip.title)
                record = diagnostics_by_clip.get(id(clip))
                if record is not None:
                    record.update({"decision": "reject", "reason": duplicate_reason})
                rejected = True
            break
        if not replaced and not rejected:
            kept.append(clip)

    # Do not silently hide medium-potential moments: the cap applies to all
    # qualifying candidates, sorted by editorial score.
    kept = kept[:max_clips]
    kept_ids = {id(clip) for clip in kept}
    for clip in scored:
        if id(clip) not in kept_ids:
            record = diagnostics_by_clip.get(id(clip))
            if record is not None and record.get("decision") == "keep":
                record.update({"decision": "reject", "reason": "max_clips_cap"})
    kept.sort(key=lambda clip: clip.start)
    return kept, diagnostics


def rank_candidates(
    candidates: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    **kwargs: Any,
) -> list[RankedClip]:
    """Score, de-duplicate, resolve overlaps and return the best clips."""

    ranked, _diagnostics = rank_candidates_with_diagnostics(candidates, segments, **kwargs)
    return ranked


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def score_breakdown(clip: RankedClip) -> list[dict[str, Any]]:
    """UI-friendly breakdown with weights and weighted contributions."""
    rows = []
    for key, weight in WEIGHTS.items():
        value = clip.scores.get(key, 0.0)
        rows.append(
            {
                "key": key,
                "label": DIMENSION_LABELS[key],
                "value": value,
                "weight": weight,
                "weighted": round(value * weight, 2),
            }
        )
    return rows
