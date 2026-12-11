"""Multi-signal live pulse detection.

Chat remains the primary signal when available, but audio peaks, voice
activity, visual motion, and context changes can now qualify a moment on their
own.  This is what makes auto-detection useful for HLS/no-chat streams and for
screams, laughter, clutch plays, or sudden on-screen action that never shows up
in chat.

The original four chat signals are preserved unchanged for numeric
configurations: message velocity (40%), reaction keywords (30%), unique
participants (20%), and emote density (10%).
"""

from __future__ import annotations

import re
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any

from app.services.live.base import ChatMessage
from app.services.detection_config import (
    ClipPotential,
    SensitivityLevel,
    classify_potential,
    effective_live_threshold,
    effective_live_velocity_gate,
    resolve_sensitivity_level,
    tuning_for,
)

REACTION_KEYWORDS: tuple[str, ...] = (
    "clutch", "insane", "crazy", "no way", "holy", "holy shit", "what", "wow",
    "omg", "gg", "lmao", "lol", "pog", "poggers", "lets go", "let's go",
    "nice", "huge", "big", "clip it", "clip that", "did you see", "oh my god",
    "bro", "chat", "win", "lost", "rip", "fail", "cracked", "goat", "sheesh",
    "yikes", "what a", "unbelievable", "legend", "mvp", "ez", "clapped",
    "destroyed", "one shot", "headshot", "ace", "save", "goal", "touchdown",
    # Broader reactions: funny moments, releases, controversy, and shocks.
    "funny", "hilarious", "scream", "shocked", "shocking", "rage", "angry",
    "argument", "drama", "cry", "sad", "emotional", "celebrate", "congrats",
    "unexpected", "wait", "bro", "nah", "actually", "bet", "insanity",
)

_EMOJI_RE = re.compile(
    "[\U0001F1E0-\U0001F1FF\U0001F300-\U0001FAFF\U0001F900-\U0001F9FF"
    "\U0001F680-\U0001F6FF\u2600-\u27BF\u2B00-\u2BFF\u2700-\u27BF]+",
    flags=re.UNICODE,
)
_WORD_RE = re.compile("[a-z0-9']+")


def extract_emojis(text: str) -> list[str]:
    found: list[str] = []
    for match in _EMOJI_RE.finditer(text or ""):
        found.extend(list(match.group(0)))
    return found


def keyword_hits(text: str) -> list[str]:
    lowered = f" {' '.join(_WORD_RE.findall((text or '').lower()))} "
    hits: list[str] = []
    for keyword in REACTION_KEYWORDS:
        if keyword in lowered:
            hits.append(keyword)
    return hits


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


@dataclass
class PulseScore:
    score: float
    velocity: float
    baseline: float
    velocity_score: float
    keyword_score: float
    participant_score: float
    emoji_score: float
    message_count: int
    participant_count: int
    emoji_count: int
    keyword_hits: list[str] = field(default_factory=list)
    signals: int = 0
    threshold: float = 65.0
    should_emit: bool = False
    window_start: float = 0.0
    window_end: float = 0.0
    reason: str = ""
    # Additive fields used by the enhanced detection pipeline.
    potential: str | None = None
    media_signals: dict[str, float] = field(default_factory=dict)
    triggered_signals: list[str] = field(default_factory=list)
    discard_reason: str | None = None
    evaluation_ms: float = 0.0
    peak_at: float = 0.0
    top_author_share: float = 0.0
    conversation_diverse: bool = True
    chat_quality: float = 50.0
    review: dict[str, Any] | None = None

    @property
    def signals_json(self) -> dict[str, Any]:
        return {
            "velocity": round(self.velocity_score, 1),
            "keywords": round(self.keyword_score, 1),
            "participants": round(self.participant_score, 1),
            "emoji": round(self.emoji_score, 1),
            "messages": self.message_count,
            "unique_participants": self.participant_count,
            "emotes": self.emoji_count,
            "velocity_per_sec": round(self.velocity, 3),
            "baseline_per_sec": round(self.baseline, 3),
            "keywords_hit": self.keyword_hits[:12],
            "media_signals": {k: round(v, 3) for k, v in self.media_signals.items()},
            "triggered_signals": self.triggered_signals,
            "potential": self.potential,
            "discard_reason": self.discard_reason,
            "evaluation_ms": round(self.evaluation_ms, 1),
            "peak_at": round(self.peak_at, 3),
            "top_author_share": round(self.top_author_share, 3),
            "conversation_diverse": self.conversation_diverse,
            "chat_quality": round(self.chat_quality, 1),
            "review": dict(self.review) if self.review else None,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 2),
            "threshold": round(self.threshold, 2),
            "should_emit": self.should_emit,
            "potential": self.potential,
            "signals": self.signals_json,
            "window_start": round(self.window_start, 3),
            "window_end": round(self.window_end, 3),
            "reason": self.reason,
            "review": dict(self.review) if self.review else None,
        }


@dataclass
class ChatPulseDetector:
    window_sec: float = 12.0
    sensitivity: float = 0.5
    min_score: float = 65.0
    cooldown_sec: float = 25.0
    merge_sec: float = 8.0
    sensitivity_level: SensitivityLevel | str | None = None

    def __post_init__(self) -> None:
        self.window_sec = max(5.0, float(self.window_sec))
        self.sensitivity = _clamp(float(self.sensitivity), 0.0, 1.0)
        self.min_score = _clamp(float(self.min_score), 1.0, 100.0)
        self.cooldown_sec = max(0.0, float(self.cooldown_sec))
        self.merge_sec = max(0.0, float(self.merge_sec))
        self.level = resolve_sensitivity_level(
            self.sensitivity_level, self.sensitivity, "balanced"
        )
        self.tuning = tuning_for(self.level)
        self._messages: deque[ChatMessage] = deque(maxlen=5000)
        self._baseline = 0.3
        self._last_emit_at = float("-inf")
        self._last_score = 0.0
        # (stream time, combined strength, audio peak) for boundary anchoring.
        self._media_peaks: deque[tuple[float, float, float]] = deque(maxlen=240)

    def configure(
        self,
        *,
        sensitivity: float | None = None,
        min_score: float | None = None,
        cooldown_sec: float | None = None,
        merge_sec: float | None = None,
        sensitivity_level: SensitivityLevel | str | None = None,
    ) -> None:
        if sensitivity is not None:
            self.sensitivity = _clamp(float(sensitivity), 0.0, 1.0)
        if min_score is not None:
            self.min_score = _clamp(float(min_score), 1.0, 100.0)
        if cooldown_sec is not None:
            self.cooldown_sec = max(0.0, float(cooldown_sec))
        if merge_sec is not None:
            self.merge_sec = max(0.0, float(merge_sec))
        if sensitivity_level is not None:
            self.level = resolve_sensitivity_level(sensitivity_level, None, self.level)
            self.tuning = tuning_for(self.level)
        elif sensitivity is not None:
            # Do not silently override an explicitly configured level.
            pass

    def add(self, message: ChatMessage) -> None:
        self._messages.append(message)
        cutoff = message.at - max(90.0, self.window_sec * 4)
        while self._messages and self._messages[0].at < cutoff:
            self._messages.popleft()

    def seed(self, messages: list[ChatMessage]) -> None:
        for message in sorted(messages, key=lambda item: item.at):
            self.add(message)

    @property
    def last_emit_at(self) -> float:
        return self._last_emit_at

    def mark_emitted(self, at: float) -> None:
        self._last_emit_at = at

    def observe_media(self, now: float, media_signals: dict[str, float] | None) -> None:
        """Record the strongest recent media sample so clips anchor on the peak."""

        media = self._normalize_media_signals(media_signals)
        if not media:
            return
        strength = max(media.values())
        peak = float(media.get("audio_peak", 0.0))
        self._media_peaks.append((float(now), strength, peak))
        while self._media_peaks and self._media_peaks[0][0] < now - max(60.0, self.window_sec * 4):
            self._media_peaks.popleft()

    def _effective_threshold(self) -> float:
        return effective_live_threshold(self.level, self.min_score, self.sensitivity)

    def _effective_velocity_gate(self) -> float:
        return effective_live_velocity_gate(self.level, 40.0, self.sensitivity)

    def evaluate(
        self,
        now: float,
        *,
        allow_emit: bool = True,
        media_signals: dict[str, float] | None = None,
    ) -> PulseScore:
        window_start = max(0.0, now - self.window_sec)
        recent = [
            message for message in self._messages
            if window_start <= message.at <= now + 1.0
        ]
        count = len(recent)
        velocity = count / self.window_sec if self.window_sec else 0.0
        participants = {
            message.author for message in recent if message.author
        }
        author_counts = Counter(message.author for message in recent if message.author)
        top_author_share = (
            max(author_counts.values()) / max(1, count) if author_counts else 0.0
        )
        # A burst is a conversation only when several viewers participate. A
        # single spammer repeating reaction words must not masquerade as one.
        conversation_diverse = count < 5 or (
            len(participants) >= 2 and top_author_share < 0.65
        )
        diversity_factor = 1.0 if conversation_diverse else max(
            0.15, len(participants) / max(3, count * 0.25)
        )

        emoji_count = 0
        hits: list[str] = []
        for message in recent:
            emoji_count += len(message.emojis or []) + len(extract_emojis(message.text))
            hits.extend(keyword_hits(message.text))

        keyword_counts = Counter(hits)
        unique_hits = list(keyword_counts.keys())
        baseline = max(self._baseline, 0.2)
        ratio = velocity / baseline if baseline else 0.0
        velocity_score = _clamp((ratio - 1.0) / 3.0 * 100.0)
        keyword_score = _clamp(
            len(hits) / max(count, 1) / 0.35 * 100.0 * diversity_factor
        )
        participant_score = _clamp(len(participants) / 10.0 * 100.0)
        emoji_score = _clamp(
            emoji_count / max(count, 1) / 0.6 * 100.0 * (0.5 + 0.5 * diversity_factor)
        )

        chat_score = round(
            0.4 * velocity_score
            + 0.3 * keyword_score
            + 0.2 * participant_score
            + 0.1 * emoji_score,
            1,
        )

        media = self._normalize_media_signals(media_signals)
        active_media = {
            name: value for name, value in media.items() if value >= 0.35
        }
        media_strength = max(media.values(), default=0.0)
        recent_peaks = [
            sample for sample in self._media_peaks
            if window_start <= sample[0] <= now + 1.0
        ]
        if recent_peaks:
            peak_at = max(recent_peaks, key=lambda sample: sample[1])[0]
        else:
            peak_at = now
        chat_quality = _clamp(
            0.25 * velocity_score + 0.25 * keyword_score
            + 0.3 * participant_score + 0.2 * emoji_score
        )

        if not media:
            score = chat_score
        elif chat_score >= 8.0:
            score = round(
                min(100.0, chat_score + media_strength * 22.0 + len(active_media) * 5.0),
                1,
            )
        else:
            score = round(
                min(
                    100.0,
                    48.0 + media_strength * 45.0 + max(0, len(active_media) - 1) * 7.0,
                ),
                1,
            )

        chat_signal_count = sum(
            (
                velocity_score >= 50.0,
                keyword_score >= self.tuning.keyword_score,
                participant_score >= self.tuning.participants_score,
                emoji_score >= self.tuning.emoji_score,
            )
        )
        total_signals = chat_signal_count + len(active_media)
        triggered: list[str] = []
        if velocity_score >= 50.0:
            triggered.append("chat_velocity")
        if keyword_score >= self.tuning.keyword_score:
            triggered.append("keywords")
        if participant_score >= self.tuning.participants_score:
            triggered.append("participants")
        if emoji_score >= self.tuning.emoji_score:
            triggered.append("emoji")
        triggered.extend(sorted(active_media))

        threshold = self._effective_threshold()
        velocity_gate = self._effective_velocity_gate()
        required_events = self.tuning.min_events
        if active_media:
            required_events = max(1, required_events - len(active_media))
        media_gate = 0.75 if self.level == "low" else 0.4
        chat_dominated = count >= 5 and not conversation_diverse and not active_media
        qualifies = (
            (count >= required_events or bool(active_media))
            and score >= threshold
            and total_signals >= self.tuning.min_signals
            and (velocity_score >= velocity_gate or media_strength >= media_gate)
            and not chat_dominated
        )

        should_emit = False
        discard_reason: str | None = None
        if not qualifies:
            if chat_dominated:
                discard_reason = "single_author_chat"
            elif count < required_events and not active_media:
                discard_reason = "too_few_messages"
            elif total_signals < self.tuning.min_signals:
                discard_reason = "too_few_signals"
            elif score < threshold:
                discard_reason = "score_below_threshold"
            else:
                discard_reason = "velocity_below_gate"
        elif allow_emit:
            since_last = now - self._last_emit_at
            if since_last >= self.cooldown_sec:
                should_emit = True
                self._last_emit_at = now
                self._last_score = max(self._last_score, score)
            elif since_last < self.merge_sec:
                discard_reason = "merged_into_previous_pulse"
            else:
                discard_reason = "cooldown_active"
        else:
            discard_reason = "emit_disabled"

        if not qualifies:
            # Track quiet periods so a later burst is still measured against a
            # stable baseline. Media activity contributes a proxy velocity.
            proxy_velocity = max(velocity, media_strength * 6.0)
            self._baseline = max(0.2, 0.92 * self._baseline + 0.08 * proxy_velocity)

        confidence = max(media_strength, velocity_score / 100.0)
        potential = classify_potential(
            score,
            threshold=threshold,
            signal_count=total_signals,
            confidence=confidence,
        ) if qualifies else None

        top_keywords = [word for word, _ in keyword_counts.most_common(6)]
        reason_parts = [
            f"{velocity:.2f} msg/s ({ratio:.1f}x baseline)",
            f"{len(hits)} reaction {'keyword' if len(hits) == 1 else 'keywords'}",
            f"{len(participants)} participant{'' if len(participants) == 1 else 's'}",
            f"{emoji_count} emote{'' if emoji_count == 1 else 's'}",
        ]
        if active_media:
            reason_parts.append(
                ", ".join(f"{name}={value:.2f}" for name, value in sorted(active_media.items()))
            )
        reason = ", ".join(reason_parts)
        if top_keywords:
            reason += f" — top: {', '.join(top_keywords[:4])}"
        if discard_reason:
            reason += f" [{discard_reason}]"

        return PulseScore(
            score=score,
            velocity=velocity,
            baseline=baseline,
            velocity_score=round(velocity_score, 1),
            keyword_score=round(keyword_score, 1),
            participant_score=round(participant_score, 1),
            emoji_score=round(emoji_score, 1),
            message_count=count,
            participant_count=len(participants),
            emoji_count=emoji_count,
            keyword_hits=unique_hits,
            signals=total_signals,
            threshold=round(threshold, 1),
            should_emit=should_emit,
            window_start=window_start,
            window_end=now,
            reason=reason,
            potential=potential.value if potential is not None else None,
            media_signals=media,
            triggered_signals=triggered,
            discard_reason=discard_reason,
            peak_at=round(peak_at, 3),
            top_author_share=round(top_author_share, 3),
            conversation_diverse=conversation_diverse,
            chat_quality=round(chat_quality, 1),
        )

    @staticmethod
    def _normalize_media_signals(values: dict[str, float] | None) -> dict[str, float]:
        if not values:
            return {}
        normalized: dict[str, float] = {}
        for name, value in values.items():
            if value is None:
                continue
            try:
                numeric = max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                continue
            if numeric > 0.01:
                normalized[str(name)] = numeric
        return normalized
