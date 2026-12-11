"""Deterministic multimodal evaluation of candidate moments.

This module is the shared, model-independent second stage used by both recorded
and live detection. It turns transcript context, measured media activity and
chat behaviour into explainable signals, bounded score adjustments and explicit
rejection reasons. It never calls an LLM: the goal is to make the cheap pass
honest about *why* a moment is (or is not) worth a clip.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

_TOKEN_RE = re.compile(r"[a-zA-Z0-9']+")
_SENTENCE_END_RE = re.compile(r"[.!?…]['\")\]]?$")

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "for", "from",
    "had", "has", "have", "he", "her", "here", "him", "his", "how", "i", "if", "in",
    "is", "it", "its", "just", "me", "my", "no", "not", "of", "on", "or", "our", "out",
    "so", "that", "the", "their", "them", "then", "there", "they", "this", "to", "up",
    "was", "we", "were", "what", "when", "where", "which", "who", "why", "will", "with",
    "would", "you", "your",
}

_LAUGHTER_RE = re.compile(r"\b(ha|haha|hahaha|lol|lmao|rofl|hehe)\b|[😂🤣😆]", re.IGNORECASE)
_REACTION_RE = re.compile(
    r"\b(wow|omg|insane|crazy|unbelievable|no way|holy|amazing|wild|shocked|shocking|"
    r"surprise|surprised|clutch|goal|win|won|lost|fail|funny|hilarious|rage|angry|"
    r"celebrate|congrats|incredible|perfect|impossible|again|finally)\b",
    re.IGNORECASE,
)
_PAYOFF_RE = re.compile(
    r"\b(finally|suddenly|then|result|outcome|answer|reveal|turns out|happened|did it|"
    r"made it|missed|won|lost|broke|caught|found|realized|wait|what|no way|oh my)\b",
    re.IGNORECASE,
)
_SETUP_RE = re.compile(
    r"\b(so|okay|ok|listen|imagine|remember|first|before|when|because|story|today|"
    r"yesterday|last|trying|wanted|thought|said|asked)\b",
    re.IGNORECASE,
)

_MEDIA_KEYS = (
    "audio_energy", "audio_peak", "voice_activity", "speech_activity",
    "visual_activity", "scene_change", "context_shift", "media_activity",
)
_CHAT_KEYS = (
    "messages", "message_count", "velocity", "velocity_score", "keywords", "keyword_score",
    "participants", "participant_score", "emoji", "emote", "unique_participants",
    "top_author_share", "keywords_hit", "keyword_hits", "conversation_diverse",
)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    if not math.isfinite(float(value)):
        return low
    return max(low, min(high, float(value)))


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text or "")


def _content_tokens(text: str) -> list[str]:
    return [
        token.lower().strip("'")
        for token in _tokens(text)
        if len(token) > 2 and token.lower().strip("'") not in _STOPWORDS
    ]


def _stem(token: str) -> str:
    for suffix in ("ingly", "edly", "ing", "ers", "ies", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _range_text(segments: list[dict[str, Any]], start: float, end: float) -> str:
    parts: list[str] = []
    for segment in segments:
        try:
            seg_start = float(segment["start"])
            seg_end = float(segment["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if seg_end > start + 0.01 and seg_start < end - 0.01:
            text = str(segment.get("text", "")).strip()
            if text:
                parts.append(text)
    return " ".join(parts)


@dataclass
class MomentFeatures:
    """Measurable facts extracted from one candidate and its surroundings."""

    transcript: str = ""
    before_transcript: str = ""
    after_transcript: str = ""
    word_count: int = 0
    sentence_count: int = 0
    question_count: int = 0
    exclamation_count: int = 0
    laughter_count: int = 0
    reaction_count: int = 0
    payoff_count: int = 0
    setup_count: int = 0
    after_payoff_count: int = 0
    caps_ratio: float = 0.0
    repetition: float = 0.0
    token_diversity: float = 0.0
    word_coverage: float = 0.0
    media_signals: dict[str, float] = field(default_factory=dict)
    chat_signals: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "transcript_preview": self.transcript[:600],
            "before_context": self.before_transcript[:400],
            "after_context": self.after_transcript[:400],
            "word_count": self.word_count,
            "sentence_count": self.sentence_count,
            "question_count": self.question_count,
            "exclamation_count": self.exclamation_count,
            "laughter_count": self.laughter_count,
            "reaction_count": self.reaction_count,
            "payoff_count": self.payoff_count,
            "setup_count": self.setup_count,
            "after_payoff_count": self.after_payoff_count,
            "caps_ratio": round(self.caps_ratio, 3),
            "repetition": round(self.repetition, 3),
            "token_diversity": round(self.token_diversity, 3),
            "word_coverage": round(self.word_coverage, 3),
            "media_signals": {key: round(value, 3) for key, value in self.media_signals.items()},
            "chat_signals": self.chat_signals,
        }


@dataclass
class MomentEvaluation:
    """Explainable result of the cheap second-stage review."""

    features: MomentFeatures
    signals: dict[str, float] = field(default_factory=dict)
    adjustments: dict[str, float] = field(default_factory=dict)
    penalty: float = 0.0
    rejection_reasons: list[str] = field(default_factory=list)
    recommendation: str = "keep"
    confidence: float = 0.5
    summary: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "signals": {key: round(value, 1) for key, value in self.signals.items()},
            "overall": round(self.signals.get("overall", 0.0), 1),
            "score_adjustments": {key: round(value, 1) for key, value in self.adjustments.items()},
            "penalty": round(self.penalty, 1),
            "rejection_reasons": self.rejection_reasons,
            "recommendation": self.recommendation,
            "confidence": round(self.confidence, 2),
            "summary": self.summary,
            "features": self.features.as_dict(),
        }


def extract_moment_features(
    candidate: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    before_sec: float = 12.0,
    after_sec: float = 12.0,
) -> MomentFeatures:
    start = _number(candidate.get("start"))
    end = max(start + 0.1, _number(candidate.get("end"), start + 1.0))
    transcript = str(candidate.get("transcript") or _range_text(segments, start, end)).strip()
    before = _range_text(segments, max(0.0, start - before_sec), start)
    after = _range_text(segments, end, end + after_sec)

    words = _tokens(transcript)
    content = _content_tokens(transcript)
    lowered = transcript.lower()
    sentence_count = max(1, len(re.findall(r"[.!?…]", transcript))) if transcript else 0
    caps_words = [token for token in words if len(token) > 2 and token.isupper()]
    from collections import Counter

    repetitions = Counter(_stem(token) for token in content)
    repetition = (max(repetitions.values()) / len(content)) if content else 0.0

    media = {
        str(key): _clamp(_number(value), 0.0, 1.0)
        for key, value in _as_dict(candidate.get("media_signals")).items()
        if key in _MEDIA_KEYS
    }

    chat_raw = candidate.get("chat_signals")
    if chat_raw is None:
        chat_raw = candidate.get("signals_json")
    chat_source = _as_dict(chat_raw)
    chat = {
        key: chat_source[key]
        for key in _CHAT_KEYS
        if key in chat_source
    }
    for key in (
        "messages", "message_count", "velocity", "velocity_score", "keywords",
        "keyword_score", "participants", "participant_score", "emoji", "emote",
        "unique_participants", "top_author_share",
    ):
        if key in chat:
            chat[key] = round(_number(chat[key]), 3)
    for key in ("keywords_hit", "keyword_hits"):
        if key in chat and isinstance(chat[key], (list, tuple)):
            chat[key] = [str(item) for item in chat[key]][:12]

    coverage = 0.0
    seen_words: list[dict[str, Any]] = []
    for segment in segments:
        try:
            seg_start = float(segment["start"])
            seg_end = float(segment["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if seg_end <= start or seg_start >= end:
            continue
        for word in segment.get("words") or []:
            word_start = _number(word.get("start", seg_start), seg_start)
            if start - 0.05 <= word_start < end:
                seen_words.append(word)
    if words:
        coverage = min(1.0, len(seen_words) / max(1, len(words)))

    return MomentFeatures(
        transcript=transcript[:12000],
        before_transcript=before[:2000],
        after_transcript=after[:2000],
        word_count=len(words),
        sentence_count=sentence_count,
        question_count=lowered.count("?"),
        exclamation_count=lowered.count("!"),
        laughter_count=len(_LAUGHTER_RE.findall(transcript)),
        reaction_count=len(_REACTION_RE.findall(transcript)),
        payoff_count=len(_PAYOFF_RE.findall(transcript)),
        setup_count=len(_SETUP_RE.findall(transcript)),
        after_payoff_count=len(_PAYOFF_RE.findall(after)),
        caps_ratio=len(caps_words) / max(1, len(words)),
        repetition=repetition,
        token_diversity=len(set(content)) / max(1, len(content)),
        word_coverage=coverage,
        media_signals=media,
        chat_signals=chat,
    )


def _media_signals(features: MomentFeatures) -> tuple[float, int, float, float]:
    values = [value for key, value in features.media_signals.items() if key != "media_activity"]
    peak = max(features.media_signals.values(), default=0.0)
    active = sum(1 for value in values if value >= 0.35)
    voice = max(
        features.media_signals.get("voice_activity", 0.0),
        features.media_signals.get("speech_activity", 0.0),
    )
    change = max(
        features.media_signals.get("scene_change", 0.0),
        features.media_signals.get("context_shift", 0.0),
    )
    return peak, active, voice, change


def _chat_signals(features: MomentFeatures) -> tuple[float, int, float, bool]:
    chat = features.chat_signals
    messages = _number(chat.get("messages", chat.get("message_count", 0)))
    participants = _number(chat.get("participants", chat.get("unique_participants", 0)))
    dominance = _number(chat.get("top_author_share", 0.0))
    diversity = _number(chat.get("conversation_diverse", 1 if participants >= 2 else 0))
    if messages <= 0:
        return 0.0, int(participants), dominance, True
    return messages, int(participants), dominance, bool(diversity)


def evaluate_moment(
    candidate: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    before_sec: float = 12.0,
    after_sec: float = 12.0,
    sensitivity_level: str = "balanced",
    editorial_baseline: float | None = None,
) -> MomentEvaluation:
    """Evaluate one candidate without mutating it or calling external services."""

    features = extract_moment_features(candidate, segments, before_sec=before_sec, after_sec=after_sec)
    peak, active_media, voice, change = _media_signals(features)
    messages, participants, dominance, diverse_chat = _chat_signals(features)
    has_media = bool(features.media_signals)
    has_chat = messages > 0

    substance = _clamp(
        30.0
        + min(38.0, features.word_count * 0.9)
        + min(14.0, features.sentence_count * 4.0)
        + 12.0 * features.token_diversity
        + 10.0 * features.word_coverage
        - 30.0 * features.repetition
    )
    expressiveness = _clamp(
        18.0
        + min(28.0, features.laughter_count * 14.0)
        + min(18.0, features.exclamation_count * 6.0)
        + min(10.0, features.question_count * 4.0)
        + min(20.0, features.reaction_count * 7.0)
        + min(14.0, features.caps_ratio * 60.0)
        + 8.0 * features.token_diversity
    )
    narrative = _clamp(
        30.0
        + min(20.0, features.setup_count * 8.0)
        + min(24.0, features.payoff_count * 12.0)
        + min(18.0, features.after_payoff_count * 9.0)
        + (12.0 if features.before_transcript else 0.0)
        + (12.0 if features.after_transcript else 0.0)
        + (6.0 if features.sentence_count >= 2 else 0.0)
    )

    # Missing modalities are neutral, never a penalty. This is what keeps a
    # quiet funny line or a no-chat HLS stream scoreable.
    if not has_media:
        media_support = 50.0
    elif peak >= 0.72 and max(substance, expressiveness) < 42.0:
        media_support = 18.0
    else:
        media_support = _clamp(
            25.0 + 40.0 * peak + 8.0 * active_media + 12.0 * max(substance, expressiveness) / 100.0
            + 10.0 * voice + 8.0 * change
        )

    if not has_chat:
        chat_support = 50.0
    else:
        keyword_score = _number(features.chat_signals.get("keyword_score", features.chat_signals.get("keywords", 0)))
        participant_score = _number(
            features.chat_signals.get("participant_score", features.chat_signals.get("participants", 0))
        )
        velocity_score = _number(
            features.chat_signals.get("velocity_score", features.chat_signals.get("velocity", 0))
        )
        chat_support = _clamp(
            16.0 + 0.22 * velocity_score + 0.20 * keyword_score
            + 0.28 * participant_score + min(12.0, messages * 0.4)
            - (32.0 if not diverse_chat else 0.0)
            - (24.0 if dominance >= 0.65 else 0.0)
        )

    boundary = _clamp(55.0 + 40.0 * features.word_coverage + 5.0 * (features.sentence_count > 0))
    context = _clamp(
        35.0 + (20.0 if features.before_transcript else 0.0)
        + (20.0 if features.after_transcript else 0.0)
        + min(20.0, features.sentence_count * 6.0)
        + min(10.0, features.word_count * 0.4)
    )

    measured_overall = _clamp(
        0.28 * substance + 0.22 * expressiveness + 0.17 * narrative
        + 0.13 * media_support + 0.10 * chat_support + 0.05 * boundary + 0.05 * context
    )
    # A candidate that already carries LLM judgements should not be dragged down
    # merely because the deterministic pass cannot measure every nuance.
    if editorial_baseline is None:
        llm_scores = _as_dict(candidate.get("llm_scores"))
        values = [_number(llm_scores.get(key)) for key in ("hook", "emotion", "standalone", "value", "story", "pacing") if llm_scores.get(key) is not None]
        editorial_baseline = sum(values) / len(values) if values else 50.0
    editorial_overall = _clamp(0.62 * measured_overall + 0.38 * _clamp(editorial_baseline))

    reasons: list[str] = []
    penalty = 0.0
    low_content = features.word_count < 8 or (
        features.word_count < 16 and features.token_diversity < 0.65 and not features.payoff_count
    )
    if (
        has_media
        and peak >= 0.72
        and voice < 0.55
        and change < 0.55
        and features.payoff_count == 0
        and narrative < 55.0
        and (substance < 55.0 or low_content)
        and expressiveness < 55.0
    ):
        reasons.append("loud_without_content")
        penalty += 10.0
    if features.word_count < 8 and (
        active_media < 2 or features.token_diversity < 0.6 or features.repetition > 0.3
    ):
        reasons.append("low_substance")
        penalty += 7.0
    if features.repetition > 0.34 and features.word_count >= 8 and narrative < 48.0:
        reasons.append("repetitive_reaction")
        penalty += 6.0
    if has_media and peak <= 0.12 and features.word_count < 8 and messages < 3:
        reasons.append("silence_without_content")
        penalty += 8.0
    if (features.reaction_count or features.payoff_count) and not features.before_transcript and not features.after_transcript and features.word_count < 20:
        reasons.append("contextless_event")
        penalty += 5.0
    if features.word_count >= 8 and narrative < 35.0:
        reasons.append("weak_payoff")
        penalty += 4.0
    if has_chat and messages >= 5 and dominance >= 0.65 and active_media < 2:
        reasons.append("single_author_chat")
        penalty += 7.0
    keyword_hits = features.chat_signals.get("keywords_hit") or []
    if isinstance(keyword_hits, (list, tuple)) and messages >= 12 and len(set(str(item) for item in keyword_hits)) <= 1 and active_media == 0:
        reasons.append("repetitive_chat")
        penalty += 5.0
    penalty = min(18.0, penalty)

    # Rejection flags must be able to outweigh a generous LLM baseline. Without
    # this, a high-scored but contentless scream could outrank a quiet punchline.
    overall = _clamp(editorial_overall - 0.6 * penalty - (8.0 if "loud_without_content" in reasons else 0.0))
    signals = {
        "substance": substance,
        "expressiveness": expressiveness,
        "narrative": narrative,
        "media_support": media_support,
        "chat_support": chat_support,
        "boundary": boundary,
        "context": context,
        "overall": overall,
        "measured_overall": measured_overall,
        "editorial_overall": editorial_overall,
    }

    # Bounded adjustments keep any one modality from taking over the editorial
    # score. The ranker remains the owner of the final number.
    positive = 1.0 if overall >= 68.0 else 0.5 if overall >= 58.0 else 0.0
    valence = _clamp((overall - 58.0) / 10.0, -5.0, 5.0)
    adjustments = {
        "hook": round(valence * 0.6 + (1.0 if positive and features.setup_count else 0.0), 1),
        "emotion": round(valence + (3.0 if expressiveness >= 65.0 else 0.0), 1),
        "standalone": round(valence * 0.5 + (2.0 if context >= 70.0 else 0.0), 1),
        "value": round(valence * 0.4, 1),
        "story": round(valence * 0.7 + (2.0 if features.payoff_count else 0.0), 1),
        "pacing": round(valence * 0.5, 1),
    }
    if "loud_without_content" in reasons:
        adjustments["emotion"] -= 10.0
        adjustments["pacing"] -= 6.0
        adjustments["hook"] -= 3.0
    if "low_substance" in reasons:
        adjustments["emotion"] -= 4.0
        adjustments["story"] -= 5.0
    if "single_author_chat" in reasons or "repetitive_chat" in reasons:
        adjustments["emotion"] -= 3.0
    adjustments = {
        key: round(_clamp(value, -12.0, 8.0), 1) for key, value in adjustments.items()
    }

    severe = {"loud_without_content", "low_substance", "silence_without_content", "single_author_chat"}
    if reasons and (severe.intersection(reasons) or overall < 58.0):
        recommendation = "reject"
    elif reasons or overall < 70.0:
        recommendation = "review"
    else:
        recommendation = "keep"

    confidence = _clamp(
        35.0 + (18.0 if features.word_coverage else 0.0) + (15.0 if has_media else 0.0)
        + (15.0 if has_chat else 0.0) + min(15.0, features.word_count * 0.6)
    ) / 100.0
    summary_parts = [
        f"content={substance:.0f}",
        f"expression={expressiveness:.0f}",
        f"story={narrative:.0f}",
    ]
    if has_media:
        summary_parts.append(f"media={media_support:.0f}")
    if has_chat:
        summary_parts.append(f"chat={chat_support:.0f}")
    if reasons:
        summary_parts.append("flags=" + ",".join(reasons))
    return MomentEvaluation(
        features=features,
        signals=signals,
        adjustments=adjustments,
        penalty=penalty,
        rejection_reasons=reasons,
        recommendation=recommendation,
        confidence=confidence,
        summary="; ".join(summary_parts),
    )


def refine_boundaries(
    segments: list[dict[str, Any]],
    start: float,
    end: float,
    *,
    max_shift: float = 1.2,
) -> tuple[float, float, list[str]]:
    """Trim obvious leading/trailing silence using word timestamps.

    Segment snapping stays authoritative; this only removes dead air when word
    timings prove it is dead air, so boundaries remain speech-aligned.
    """

    warnings: list[str] = []
    start = float(start)
    end = max(start + 0.1, float(end))
    word_starts: list[float] = []
    word_ends: list[float] = []
    for segment in segments:
        try:
            seg_start = float(segment["start"])
            seg_end = float(segment["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if seg_end <= start or seg_start >= end:
            continue
        for word in segment.get("words") or []:
            word_start = _number(word.get("start", seg_start), seg_start)
            word_end = _number(word.get("end", seg_end), seg_end)
            if word_start >= start - 0.1 and word_start < end and word_end > word_start:
                word_starts.append(word_start)
                word_ends.append(word_end)
    if not word_starts:
        return round(start, 3), round(end, 3), warnings

    first_word = min(word_starts)
    last_word = max(word_ends)
    leading = first_word - start
    trailing = end - last_word
    new_start, new_end = start, end
    if leading > 0.7 and leading <= max_shift + 0.8:
        new_start = max(start, first_word - 0.15)
        warnings.append("Start moved forward to the first spoken word.")
    if trailing > 0.7 and trailing <= max_shift + 0.8:
        new_end = min(end, last_word + 0.2)
        warnings.append("End moved back to the last spoken word.")
    if new_end - new_start < 2.0:
        return round(start, 3), round(end, 3), []
    return round(new_start, 3), round(new_end, 3), warnings


def semantic_tokens(text: str) -> set[str]:
    """A compact content signature for practical near-duplicate detection."""

    return {_stem(token) for token in _content_tokens(text)}


def semantic_similarity(first: str, second: str) -> float:
    left, right = semantic_tokens(first), semantic_tokens(second)
    if not left or not right:
        return 0.0
    return len(left & right) / max(1, min(len(left), len(right)))


def review_live_pulse(pulse: dict[str, Any], *, sensitivity_level: str = "balanced") -> dict[str, Any]:
    """Second-stage review for a live pulse before it becomes a durable moment."""

    signals = _as_dict(pulse.get("signals"))
    media = _as_dict(signals.get("media_signals"))
    media_values = [_clamp(_number(value), 0.0, 1.0) for value in media.values()]
    active_media = [name for name, value in media.items() if _number(value) >= 0.35]
    peak = max(media_values, default=0.0)
    voice = max(_number(media.get("voice_activity")), _number(media.get("speech_activity")))
    change = max(_number(media.get("scene_change")), _number(media.get("context_shift")))

    messages = int(_number(signals.get("messages", 0)))
    participants = int(_number(signals.get("unique_participants", 0)))
    dominance = _number(signals.get("top_author_share", 0.0))
    keyword_hits = signals.get("keywords_hit") or []
    keyword_hits = [str(item) for item in keyword_hits] if isinstance(keyword_hits, (list, tuple)) else []
    chat_score = _number(signals.get("keywords", 0)) + _number(signals.get("velocity", 0))

    reasons: list[str] = []
    if messages >= 5 and dominance >= 0.65 and len(active_media) < 2:
        reasons.append("single_author_chat")
    if peak >= 0.75 and voice < 0.25 and change < 0.25 and chat_score < 40:
        reasons.append("loud_without_content")
    if messages >= 12 and len(set(keyword_hits)) <= 1 and not active_media:
        reasons.append("repetitive_chat")
    if not messages and len(active_media) == 1 and peak < 0.35:
        reasons.append("weak_media_only")

    cross_signal = bool(messages and participants >= 2 and dominance < 0.65 and active_media) or len(active_media) >= 2
    if cross_signal:
        reasons = [reason for reason in reasons if reason != "weak_media_only"]

    score = _number(pulse.get("score"))
    adjusted = _clamp(score - (7.0 if "single_author_chat" in reasons else 0.0)
                      - (9.0 if "loud_without_content" in reasons else 0.0)
                      - (5.0 if "repetitive_chat" in reasons else 0.0)
                      + (3.0 if cross_signal else 0.0))
    accept = not reasons and adjusted >= _number(pulse.get("threshold"), 65.0) - 6.0
    if sensitivity_level == "high" and reasons == ["weak_media_only"] and peak >= 0.3:
        accept = True
        reasons = []

    anchor = _number(signals.get("peak_at"), _number(pulse.get("window_end")))
    if anchor <= 0 or anchor < _number(pulse.get("window_start")) - 1:
        anchor = _number(pulse.get("window_end"))

    return {
        "accepted": bool(accept),
        "review_score": round(adjusted, 1),
        "anchor": round(anchor, 3),
        "reasons": reasons,
        "cross_signal": bool(cross_signal),
        "confidence": round(_clamp(45.0 + 20.0 * peak + 10.0 * min(1.0, messages / 8.0) + (12.0 if cross_signal else 0.0)) / 100.0, 2),
        "summary": "accepted" if accept else "rejected: " + ",".join(reasons),
    }
