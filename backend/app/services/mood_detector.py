"""Mood detection: one batched LLM call with a deterministic fallback.

The LLM decides the dominant emotional tone of each clip. If Ollama is
unavailable, times out, or returns malformed JSON, a deterministic heuristic
keeps the pipeline moving. Every result is validated and fingerprinted so it can
be cached on the clip and reused until the transcript changes.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from app.config import settings
from app.core.logging import get_logger
from app.schemas.mood import (
    DEFAULT_ANIMATIONS,
    DEFAULT_PALETTES,
    DEFAULT_STYLES,
    MOOD_IDS,
    MoodBatchResponse,
    MoodResult,
    normalize_mood,
)
from app.services.llm.base import ChatProvider, extract_json
from app.services.prompts import MOOD_PROMPT_VERSION, MOOD_SYSTEM_PROMPT, build_mood_prompt

logger = get_logger("services.mood_detector")

MOOD_LABELS: dict[str, str] = {
    "exciting": "Exciting / hype",
    "funny": "Funny / comedy",
    "dramatic": "Dramatic",
    "inspirational": "Inspirational",
    "educational": "Educational",
    "angry": "Angry / intense",
    "sad": "Sad / emotional",
    "conversational": "Conversational",
}

MOOD_DESCRIPTIONS: dict[str, str] = {
    "exciting": "High energy, reveals and celebration — bold, fast captions.",
    "funny": "Punchlines and playful timing — bouncy captions with a bright accent.",
    "dramatic": "Tension and stakes — cinematic serif captions with slow fades.",
    "inspirational": "Encouragement and growth — clean captions with a confident slide.",
    "educational": "Explanations and facts — calm, highly readable captions.",
    "angry": "Outrage and confrontation — heavy uppercase captions with a red accent.",
    "sad": "Vulnerability and regret — soft serif captions with a violet accent.",
    "conversational": "Podcast chat and interviews — balanced word-by-word captions.",
}

_STOPWORDS = {
    "the",
    "and",
    "for",
    "that",
    "this",
    "with",
    "you",
    "your",
    "are",
    "was",
    "were",
    "have",
    "has",
    "had",
    "but",
    "not",
    "from",
    "they",
    "them",
    "what",
    "when",
    "where",
    "which",
    "who",
    "how",
    "why",
    "all",
    "can",
    "will",
    "just",
    "about",
    "into",
    "than",
    "then",
    "there",
    "their",
    "our",
    "out",
    "one",
    "two",
    "get",
    "got",
    "like",
    "really",
    "very",
    "much",
    "more",
    "most",
    "some",
    "any",
    "because",
    "been",
    "being",
    "would",
    "could",
    "should",
    "does",
    "did",
    "doing",
    "here",
    "now",
    "also",
    "its",
    "it's",
    "i'm",
    "don't",
    "you're",
    "we're",
    "that's",
}

_LAUGH_RE = re.compile(r"\b(?:ha(?:ha)+|lol|lmao|rofl|hehe|hihi)\b|[😂🤣😆]", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9']+")

_KEYWORDS: dict[str, set[str]] = {
    "exciting": {
        "amazing",
        "incredible",
        "insane",
        "huge",
        "massive",
        "unbelievable",
        "crazy",
        "best",
        "win",
        "winning",
        "record",
        "launch",
        "wow",
        "boom",
        "epic",
        "legendary",
    },
    "funny": {"joke", "funny", "hilarious", "laugh", "kidding", "pun", "comedy", "silly", "ridiculous"},
    "dramatic": {"suddenly", "everything", "nothing", "truth", "secret", "forever", "silence", "finally", "never"},
    "inspirational": {
        "believe",
        "dream",
        "possible",
        "strength",
        "courage",
        "grow",
        "better",
        "future",
        "change",
        "hope",
        "purpose",
    },
    "educational": {
        "because",
        "therefore",
        "first",
        "second",
        "third",
        "step",
        "learn",
        "example",
        "reason",
        "means",
        "actually",
        "study",
        "research",
        "data",
        "number",
        "percent",
        "framework",
    },
    "angry": {
        "hate",
        "angry",
        "furious",
        "stupid",
        "ridiculous",
        "wrong",
        "stop",
        "fight",
        "damn",
        "hell",
        "outrageous",
        "unacceptable",
        "enough",
    },
    "sad": {"sad", "cry", "crying", "miss", "sorry", "alone", "pain", "hurt", "grief", "broken", "tears", "goodbye"},
    "conversational": {"think", "guess", "maybe", "right", "okay", "anyway", "well", "actually", "mean"},
}

_PHRASE_SIGNALS: dict[str, tuple[str, ...]] = {
    "inspirational": ("never give up", "keep going", "you can do", "believe in", "one step at a time"),
    "conversational": ("you know", "i mean", "kind of", "sort of", "to be honest"),
    "dramatic": ("and then", "but here's", "the truth is", "all of a sudden"),
    "educational": ("how to", "the reason is", "for example", "the first step", "what happens is"),
}


@dataclass
class MoodDetectionResult:
    moods: list[MoodResult]
    provider: str
    model: str
    latency_ms: int
    used_fallback: bool = False


def text_fingerprint(text: str, model: str | None, prompt_version: str = MOOD_PROMPT_VERSION) -> str:
    payload = f"{prompt_version}|{model or ''}|{' '.join(str(text or '').lower().split())}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _default_result(
    mood: str,
    *,
    confidence: float,
    reason: str,
    emphasis_words: list[str] | None = None,
    emphasis_phrases: list[str] | None = None,
    source: str = "heuristic",
    model: str | None = None,
    fingerprint: str = "",
) -> MoodResult:
    mood = normalize_mood(mood)
    return MoodResult(
        mood=mood,
        secondary_mood=None,
        confidence=confidence,
        recommended_style=DEFAULT_STYLES.get(mood, "modern_podcast"),
        emphasis_words=emphasis_words or [],
        emphasis_phrases=emphasis_phrases or [],
        animation=DEFAULT_ANIMATIONS.get(mood, "pop"),
        palette=DEFAULT_PALETTES.get(mood, DEFAULT_PALETTES["conversational"]),
        reason=reason,
        source=source,
        model=model,
        prompt_version=MOOD_PROMPT_VERSION,
        fingerprint=fingerprint,
    )


def manual_mood(mood_id: str) -> MoodResult:
    """Build the deterministic package used when the user overrides the mood."""
    mood = normalize_mood(mood_id)
    return _default_result(
        mood,
        confidence=1.0,
        reason="Manual mood override.",
        source="manual",
    )


def _emphasis_words(text: str) -> list[str]:
    counts: dict[str, int] = {}
    display: dict[str, str] = {}
    for raw in _WORD_RE.findall(text):
        word = raw.strip("'").lower()
        if len(word) < 4 or word in _STOPWORDS or word.isdigit():
            continue
        counts[word] = counts.get(word, 0) + 1
        display.setdefault(word, raw.strip("'"))
    ranked = sorted(counts, key=lambda word: (counts[word], len(word)), reverse=True)
    return [display[word] for word in ranked[:5]]


def heuristic_mood(
    text: str,
    *,
    title: str = "",
    wpm: float | None = None,
    model: str | None = None,
) -> MoodResult:
    """Deterministic fallback classifier.

    It deliberately leans on structural signals (punctuation density, sentence
    length, repetition, casing, pacing) before keyword evidence. That keeps it
    useful when the LLM is unavailable without pretending to be semantic.
    """
    cleaned = " ".join(str(text or "").split())
    combined = f"{title} {cleaned}".strip()
    words = _WORD_RE.findall(cleaned)
    word_count = max(1, len(words))
    sentences = [part for part in re.split(r"[.!?…]+", cleaned) if part.strip()]
    sentence_count = max(1, len(sentences))
    avg_sentence = word_count / sentence_count
    exclamations = cleaned.count("!")
    questions = cleaned.count("?")
    ellipses = cleaned.count("…") + cleaned.count("...")
    upper_words = sum(1 for word in words if len(word) > 2 and word.isupper())
    repeated = word_count - len({word.lower() for word in words})
    laughter = len(_LAUGH_RE.findall(cleaned))
    lower = cleaned.lower()
    scores = {mood: 0.0 for mood in MOOD_IDS}

    # Structural signals -------------------------------------------------
    scores["exciting"] += 2.4 * min(exclamations, 5)
    scores["exciting"] += 1.2 if avg_sentence < 9 else 0.0
    scores["exciting"] += 0.8 * min(repeated, 4)
    if wpm:
        scores["exciting"] += 1.8 if wpm >= 170 else 0.0
        scores["conversational"] += 1.2 if 120 <= wpm < 170 else 0.0
        scores["sad"] += 1.0 if wpm < 105 else 0.0
        scores["dramatic"] += 0.8 if wpm < 115 else 0.0

    scores["angry"] += 1.6 * min(exclamations, 4)
    scores["angry"] += 1.4 * min(upper_words, 4)
    scores["angry"] += 1.0 if avg_sentence < 8 else 0.0
    scores["angry"] += 0.6 if "?!" in cleaned or "!?" in cleaned else 0.0

    scores["funny"] += 4.0 * min(laughter, 3)
    scores["funny"] += 0.8 if avg_sentence < 12 else 0.0

    scores["dramatic"] += 1.5 * min(ellipses, 3)
    scores["dramatic"] += 1.0 if avg_sentence > 16 else 0.0
    scores["dramatic"] += 0.6 * min(cleaned.count("—") + cleaned.count("-"), 3)

    scores["sad"] += 1.6 * min(ellipses, 3)
    scores["sad"] += 1.0 if avg_sentence > 14 else 0.0
    scores["sad"] += 0.8 if wpm and wpm < 110 else 0.0

    scores["educational"] += 1.2 if avg_sentence > 14 else 0.0
    scores["educational"] += 1.0 if questions else 0.0
    scores["educational"] += 0.6 * min(len(re.findall(r"\b\d+[%]?\b", cleaned)), 3)

    scores["inspirational"] += 0.9 if exclamations and avg_sentence < 14 else 0.0
    scores["conversational"] += 1.0 if questions else 0.0
    scores["conversational"] += 0.8 if 8 <= avg_sentence <= 18 else 0.0

    # Keyword evidence (lower weight than structure) ---------------------
    tokens = {word.lower() for word in words}
    for mood, keywords in _KEYWORDS.items():
        hits = len(tokens & keywords)
        if hits:
            scores[mood] += min(2.4, 0.7 * hits)
    for mood, phrases in _PHRASE_SIGNALS.items():
        hits = sum(1 for phrase in phrases if phrase in lower)
        if hits:
            scores[mood] += min(2.0, 0.8 * hits)

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_mood, top_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0
    if top_score <= 0.5:
        top_mood = "conversational"
        confidence = 0.35
    else:
        margin = (top_score - second_score) / max(1.0, top_score)
        confidence = max(0.38, min(0.82, 0.45 + 0.45 * margin))

    secondary = None
    if second_score > 0 and (top_score - second_score) / max(1.0, top_score) < 0.18:
        secondary = ranked[1][0]

    result = _default_result(
        top_mood,
        confidence=round(confidence, 3),
        reason=f"Heuristic tone estimate from punctuation, pacing and wording ({MOOD_LABELS[top_mood]}).",
        emphasis_words=_emphasis_words(combined),
        source="heuristic",
        model=model,
        fingerprint=text_fingerprint(combined, model),
    )
    result.secondary_mood = secondary  # type: ignore[assignment]
    return result


def mood_is_fresh(cached: dict[str, Any] | None, text: str) -> bool:
    if not cached:
        return False
    try:
        result = MoodResult.model_validate(cached)
    except PydanticValidationError:
        return False
    if not result.fingerprint:
        return True
    version = result.prompt_version or MOOD_PROMPT_VERSION
    return result.fingerprint == text_fingerprint(text, result.model, version)


def resolve_mood_for_render(
    cached: dict[str, Any] | None,
    text: str,
    render_settings: dict[str, Any] | None = None,
) -> MoodResult:
    """Resolve the mood a render should use.

    Manual overrides win, then a fresh cached LLM result, then the deterministic
    heuristic. Rendering never blocks on a model call.
    """
    settings_dict = render_settings or {}
    if str(settings_dict.get("mood_mode", "auto")) == "manual" and settings_dict.get("caption_mood"):
        return manual_mood(str(settings_dict["caption_mood"]))
    if mood_is_fresh(cached, text):
        return MoodResult.model_validate(cached)
    return heuristic_mood(text)


def _select_mood_provider(provider: ChatProvider) -> ChatProvider:
    """Optionally use a dedicated (usually newer) Ollama model for mood only."""
    requested = (settings.mood_model or "").strip()
    if not requested or settings.llm_provider != "ollama" or getattr(provider, "name", "") != "ollama":
        return provider
    if getattr(provider, "model", "") == requested:
        return provider
    from app.services.llm.ollama import OllamaProvider

    candidate = OllamaProvider(model=requested)
    healthy, message = candidate.health()
    if healthy:
        logger.info("Using dedicated mood model %s", requested)
        return candidate
    logger.info("Mood model %s is unavailable (%s); using %s", requested, message, getattr(provider, "model", "?"))
    return provider


def detect_moods(
    texts: list[str],
    *,
    provider: ChatProvider,
    titles: list[str] | None = None,
    language: str | None = None,
) -> MoodDetectionResult:
    """Classify every clip in one batched call, with a heuristic fallback."""
    if not texts:
        return MoodDetectionResult(moods=[], provider=getattr(provider, "name", "?"), model="", latency_ms=0)

    titles = list(titles or [""] * len(texts))
    if not settings.mood_detection_enabled:
        return MoodDetectionResult(
            moods=[
                heuristic_mood(text, title=titles[index] if index < len(titles) else "")
                for index, text in enumerate(texts)
            ],
            provider=getattr(provider, "name", "?"),
            model="heuristic",
            latency_ms=0,
            used_fallback=True,
        )
    active = _select_mood_provider(provider)
    model = str(getattr(active, "model", "unknown"))
    started = time.perf_counter()
    fingerprints = [text_fingerprint(text, model) for text in texts]

    payload = [
        {"id": str(index + 1), "title": titles[index] if index < len(titles) else "", "transcript": text}
        for index, text in enumerate(texts)
    ]

    try:
        response = active.complete_json(
            MOOD_SYSTEM_PROMPT,
            build_mood_prompt(payload),
            temperature=0.2,
            max_tokens=min(settings.llm_max_tokens, 1600),
        )
        raw = extract_json(response.text)
        parsed = MoodBatchResponse.model_validate(raw)
        raw_items = raw.get("clips") if isinstance(raw, dict) else None
        raw_items = raw_items if isinstance(raw_items, list) else []
        raw_by_id = {
            int(entry.get("id")): entry
            for entry in raw_items
            if isinstance(entry, dict) and str(entry.get("id", "")).strip().lstrip("-").isdigit()
        }
        by_id = {item.id: item for item in parsed.clips}
        use_order = len(parsed.clips) == len(texts) and len(by_id) < len(texts)
        results: list[MoodResult] = []
        for index, text in enumerate(texts):
            item = parsed.clips[index] if use_order else (by_id.get(index + 1) or by_id.get(index))
            raw_item = raw_items[index] if use_order and index < len(raw_items) else (raw_by_id.get(index + 1) or raw_by_id.get(index))
            # A provider that ignores the mood prompt (for example a stub or a
            # model that repeats the highlight schema) must not be trusted to
            # produce a mood. Require an explicit mood field.
            if item is None or not isinstance(raw_item, dict) or not str(raw_item.get("mood") or "").strip():
                results.append(heuristic_mood(text, title=titles[index] if index < len(titles) else "", model=model))
            else:
                results.append(
                    item.to_result(
                        source="llm",
                        model=model,
                        prompt_version=MOOD_PROMPT_VERSION,
                        fingerprint=fingerprints[index],
                    )
                )
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "Mood detection model=%s clips=%d latency=%dms moods=%s",
            model,
            len(results),
            latency_ms,
            ", ".join(result.mood for result in results),
        )
        return MoodDetectionResult(
            moods=results,
            provider=getattr(active, "name", "?"),
            model=model,
            latency_ms=latency_ms,
        )
    except Exception as exc:  # LLM failures must never break clip analysis.
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.warning("Mood detection failed (%s); using heuristic fallback", exc)
        results = [
            heuristic_mood(text, title=titles[index] if index < len(titles) else "", model=model)
            for index, text in enumerate(texts)
        ]
        return MoodDetectionResult(
            moods=results,
            provider=getattr(active, "name", "?"),
            model=model,
            latency_ms=latency_ms,
            used_fallback=True,
        )


def detect_mood(text: str, *, provider: ChatProvider, title: str = "", language: str | None = None) -> MoodResult:
    result = detect_moods([text], provider=provider, titles=[title], language=language)
    return result.moods[0] if result.moods else heuristic_mood(text, title=title)
