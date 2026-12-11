"""ASS subtitle generation with word-level highlighting and mood presets.

libass (via FFmpeg's ``ass`` filter) renders one dialogue event per spoken word.
Each event draws the caption line with the words spoken so far highlighted. That
is more portable than karaoke tags and produces reliable word-by-word
highlighting across platforms.

Two reveal modes are supported:

* ``word`` (default) — the line grows one word at a time, so each word feels
  like it lands with the voice.
* ``sentence`` — the whole line is visible immediately and the highlight walks
  across it, which reads better for slower, explanatory speech.

Mood presets change typography, palette, position and animation together. The
preset is data, not code, so adding a mood never changes the render pipeline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.schemas.mood import (
    DEFAULT_ANIMATIONS,
    DEFAULT_PALETTES,
    DEFAULT_STYLES,
    normalize_animation,
    normalize_hex,
    normalize_mood,
)

PLAY_RES_X = 1080
PLAY_RES_Y = 1920

# Reference height the presets were designed against. Font size and vertical
# margins scale with the real output height so captions keep the same visual
# weight in 9:16, 16:9 and 1:1.
_REFERENCE_HEIGHT = 1920

_PUNCT_BREAK = re.compile(r"[.!?…,;:]$")
_TOKEN_RE = re.compile(r"[a-z0-9']+")


@dataclass
class SubtitleStyle:
    preset: str = "modern_podcast"
    font: str = "Arial"
    size: int = 62
    text_color: str = "#FFFFFF"
    highlight_color: str = "#8B5CF6"
    outline_color: str = "#000000"
    outline_width: float = 4.0
    shadow: float = 2.0
    position: str = "bottom"
    margin_v: int = 260
    uppercase: bool = False
    word_pop: bool = True
    bold: bool = True
    spacing: float = 0.0
    max_words: int = 5
    max_chars: int = 26

    # Mood-aware additions -------------------------------------------------
    mood: str = ""
    animation: str = "pop"
    animation_ms: int = 110
    exit_ms: int = 120
    emphasis_color: str = "#C4B5FD"
    emphasis_words: list[str] | None = None
    emphasis_phrases: list[str] | None = None
    emphasis_highlight: bool = True
    sentence_mode: bool = False
    captions_enabled: bool = True
    # Caption box / shadow extensions. ``none`` and ``shadow_enabled=True``
    # reproduce the original preset rendering.
    background: str = "none"
    background_color: str = "#000000"
    shadow_enabled: bool = True

    @classmethod
    def from_settings(
        cls,
        settings_dict: dict[str, Any] | None,
        *,
        mood: Any = None,
        play_res_x: int = PLAY_RES_X,
        play_res_y: int = PLAY_RES_Y,
    ) -> "SubtitleStyle":
        """Build a style from render settings plus an optional validated mood.

        Precedence, highest first:

        1. Explicit user overrides (``custom_caption_style``).
        2. The mood preset and the validated mood palette.
        3. The chosen caption preset.
        4. ``SubtitleStyle`` defaults.
        """
        data = dict(settings_dict or {})
        mood_data = _mood_payload(mood)
        mood_id = normalize_mood(mood_data.get("mood")) if mood_data.get("mood") else ""
        mood_mode = str(data.get("mood_mode", "auto") or "auto").lower()
        mood_enabled = bool(mood_id) and bool(data.get("mood_styling", True)) and mood_mode != "off"
        custom = bool(data.get("custom_caption_style", False))

        if mood_enabled:
            preset = str(mood_data.get("recommended_style") or DEFAULT_STYLES.get(mood_id, "modern_podcast"))
            if preset not in PRESETS:
                preset = DEFAULT_STYLES.get(mood_id, "modern_podcast")
            base = {**PRESETS[preset], **MOOD_PRESETS.get(mood_id, {})}
            style = cls(preset=preset, **base)
            style.mood = mood_id
            palette = mood_data.get("palette") or {}
            style.text_color = normalize_hex(palette.get("text"), style.text_color)
            style.highlight_color = normalize_hex(palette.get("accent"), style.highlight_color)
            style.emphasis_color = normalize_hex(palette.get("emphasis"), style.emphasis_color)
            style.outline_color = normalize_hex(palette.get("outline"), style.outline_color)
            style.emphasis_words = list(mood_data.get("emphasis_words") or [])
            style.emphasis_phrases = list(mood_data.get("emphasis_phrases") or [])
            style.animation = normalize_animation(mood_data.get("animation") or style.animation)
        else:
            preset = str(data.get("caption_preset") or "modern_podcast")
            base = PRESETS.get(preset, PRESETS["modern_podcast"])
            style = cls(preset=preset, **base)

        # Typography and colour overrides are only applied when the caller has
        # opted in. Otherwise the default render payload (size 62, violet
        # accent) would erase every preset and mood package.
        if custom:
            if data.get("caption_font"):
                style.font = str(data["caption_font"])
            if data.get("caption_size"):
                style.size = int(data["caption_size"])
            if data.get("text_color"):
                style.text_color = str(data["text_color"])
            if data.get("highlight_color"):
                style.highlight_color = str(data["highlight_color"])
            if data.get("outline_color"):
                style.outline_color = str(data["outline_color"])
            if data.get("outline_width") is not None:
                style.outline_width = float(data["outline_width"])
            if data.get("caption_position"):
                style.position = str(data["caption_position"])
            if data.get("caption_margin_v") is not None:
                style.margin_v = int(data["caption_margin_v"])
            if "uppercase" in data:
                style.uppercase = bool(data["uppercase"])
            if "word_pop" in data:
                style.word_pop = bool(data["word_pop"])

        animation = str(data.get("caption_animation", "auto") or "auto").lower()
        if animation not in ("", "auto"):
            style.animation = normalize_animation(animation)
        style.sentence_mode = str(data.get("caption_mode", "word") or "word").lower() == "sentence"
        style.captions_enabled = bool(data.get("captions_enabled", True))
        style.emphasis_highlight = bool(data.get("emphasis_highlight", True))
        if not style.emphasis_highlight:
            style.emphasis_words = []
            style.emphasis_phrases = []

        # Caption box and shadow are render properties rather than typography
        # overrides, so they apply even when a mood preset owns the palette.
        background = str(data.get("caption_background") or "none").lower()
        style.background = background if background in ("none", "solid", "semi") else "none"
        if data.get("caption_background_color"):
            style.background_color = str(data["caption_background_color"])
        style.shadow_enabled = bool(data.get("caption_shadow", True))
        return style


# Base caption presets. Sizes are tuned for a 1080x1920 canvas and scaled to
# the real output height at build time.
PRESETS: dict[str, dict[str, Any]] = {
    "modern_podcast": {
        "font": "Arial",
        "size": 64,
        "text_color": "#FFFFFF",
        "highlight_color": "#8B5CF6",
        "outline_color": "#000000",
        "outline_width": 4.0,
        "shadow": 2.0,
        "position": "bottom",
        "margin_v": 300,
        "uppercase": False,
        "word_pop": True,
        "bold": True,
        "spacing": 0.4,
        "max_words": 5,
        "max_chars": 26,
    },
    "minimal": {
        "font": "Arial",
        "size": 52,
        "text_color": "#F5F5F5",
        "highlight_color": "#D4D4D8",
        "outline_color": "#111111",
        "outline_width": 2.0,
        "shadow": 1.0,
        "position": "bottom",
        "margin_v": 230,
        "uppercase": False,
        "word_pop": False,
        "bold": False,
        "spacing": 0.0,
        "max_words": 6,
        "max_chars": 34,
    },
    "bold_viral": {
        "font": "Arial Black",
        "size": 76,
        "text_color": "#FFFFFF",
        "highlight_color": "#FFD400",
        "outline_color": "#000000",
        "outline_width": 7.0,
        "shadow": 3.0,
        "position": "middle",
        "margin_v": 960,
        "uppercase": True,
        "word_pop": True,
        "bold": True,
        "spacing": 0.0,
        "max_words": 3,
        "max_chars": 18,
    },
    "cinematic": {
        "font": "Georgia",
        "size": 56,
        "text_color": "#F4EBDD",
        "highlight_color": "#E8B04B",
        "outline_color": "#1A1208",
        "outline_width": 2.5,
        "shadow": 4.0,
        "position": "bottom",
        "margin_v": 260,
        "uppercase": False,
        "word_pop": False,
        "bold": False,
        "spacing": 2.0,
        "max_words": 5,
        "max_chars": 28,
    },
}

# Per-mood design. Each entry is a complete override of the base preset: font,
# weight, size, colours, stroke, shadow, position, line length and animation.
MOOD_PRESETS: dict[str, dict[str, Any]] = {
    "exciting": {
        "font": "Arial Black",
        "size": 74,
        "bold": True,
        "uppercase": True,
        "spacing": 0.0,
        "text_color": "#FFFFFF",
        "highlight_color": "#FFD400",
        "emphasis_color": "#FF7A00",
        "outline_color": "#000000",
        "outline_width": 6.5,
        "shadow": 3.0,
        "position": "middle",
        "margin_v": 900,
        "max_words": 3,
        "max_chars": 18,
        "word_pop": True,
        "animation": "scale",
        "animation_ms": 140,
        "exit_ms": 100,
    },
    "funny": {
        "font": "Arial Black",
        "size": 70,
        "bold": True,
        "uppercase": False,
        "spacing": 0.2,
        "text_color": "#FFFFFF",
        "highlight_color": "#22D3EE",
        "emphasis_color": "#FDE047",
        "outline_color": "#111111",
        "outline_width": 6.0,
        "shadow": 2.5,
        "position": "bottom",
        "margin_v": 300,
        "max_words": 4,
        "max_chars": 22,
        "word_pop": True,
        "animation": "bounce",
        "animation_ms": 180,
        "exit_ms": 110,
    },
    "dramatic": {
        "font": "Georgia",
        "size": 58,
        "bold": False,
        "uppercase": False,
        "spacing": 2.0,
        "text_color": "#F4EBDD",
        "highlight_color": "#E8B04B",
        "emphasis_color": "#F59E0B",
        "outline_color": "#1A1208",
        "outline_width": 2.8,
        "shadow": 4.0,
        "position": "bottom",
        "margin_v": 270,
        "max_words": 5,
        "max_chars": 28,
        "word_pop": False,
        "animation": "fade",
        "animation_ms": 260,
        "exit_ms": 220,
    },
    "inspirational": {
        "font": "Verdana",
        "size": 60,
        "bold": True,
        "uppercase": False,
        "spacing": 0.6,
        "text_color": "#FFFFFF",
        "highlight_color": "#34D399",
        "emphasis_color": "#A7F3D0",
        "outline_color": "#052E1B",
        "outline_width": 4.0,
        "shadow": 2.5,
        "position": "bottom",
        "margin_v": 300,
        "max_words": 5,
        "max_chars": 24,
        "word_pop": True,
        "animation": "slide",
        "animation_ms": 200,
        "exit_ms": 140,
    },
    "educational": {
        "font": "Segoe UI",
        "size": 56,
        "bold": True,
        "uppercase": False,
        "spacing": 0.3,
        "text_color": "#F5F5F5",
        "highlight_color": "#38BDF8",
        "emphasis_color": "#BAE6FD",
        "outline_color": "#0B1220",
        "outline_width": 3.0,
        "shadow": 2.0,
        "position": "bottom",
        "margin_v": 260,
        "max_words": 6,
        "max_chars": 32,
        "word_pop": False,
        "animation": "fade",
        "animation_ms": 160,
        "exit_ms": 140,
    },
    "angry": {
        "font": "Impact",
        "size": 78,
        "bold": True,
        "uppercase": True,
        "spacing": 0.0,
        "text_color": "#FFFFFF",
        "highlight_color": "#EF4444",
        "emphasis_color": "#FCA5A5",
        "outline_color": "#000000",
        "outline_width": 7.0,
        "shadow": 3.0,
        "position": "middle",
        "margin_v": 920,
        "max_words": 3,
        "max_chars": 16,
        "word_pop": True,
        "animation": "shake",
        "animation_ms": 120,
        "exit_ms": 90,
    },
    "sad": {
        "font": "Georgia",
        "size": 54,
        "bold": False,
        "uppercase": False,
        "spacing": 1.6,
        "text_color": "#E5E7EB",
        "highlight_color": "#A78BFA",
        "emphasis_color": "#C4B5FD",
        "outline_color": "#111827",
        "outline_width": 2.0,
        "shadow": 3.5,
        "position": "bottom",
        "margin_v": 280,
        "max_words": 5,
        "max_chars": 30,
        "word_pop": False,
        "animation": "fade",
        "animation_ms": 320,
        "exit_ms": 260,
    },
    "conversational": {
        "font": "Arial",
        "size": 62,
        "bold": True,
        "uppercase": False,
        "spacing": 0.4,
        "text_color": "#FFFFFF",
        "highlight_color": "#8B5CF6",
        "emphasis_color": "#C4B5FD",
        "outline_color": "#000000",
        "outline_width": 4.0,
        "shadow": 2.0,
        "position": "bottom",
        "margin_v": 300,
        "max_words": 5,
        "max_chars": 26,
        "word_pop": True,
        "animation": "pop",
        "animation_ms": 130,
        "exit_ms": 110,
    },
}

# Kept as a public alias: mood is the recommended entry point for callers that
# want to list the animated caption styles in the API.
CAPTION_ANIMATIONS: tuple[str, ...] = ("none", "fade", "scale", "bounce", "slide", "shake", "pop")

# Animations that read best when applied to every new word rather than only to
# the first line of a caption group.
_PER_WORD_ANIMATIONS = {"pop", "scale", "bounce", "shake"}


def _mood_payload(mood: Any) -> dict[str, Any]:
    if mood is None:
        return {}
    if hasattr(mood, "model_dump"):
        return dict(mood.model_dump())
    if isinstance(mood, dict):
        return dict(mood)
    return {}


def mood_animation(mood_id: str) -> str:
    mood_id = normalize_mood(mood_id)
    return normalize_animation(DEFAULT_ANIMATIONS.get(mood_id, "pop"))


def mood_palette(mood_id: str) -> dict[str, str]:
    return dict(DEFAULT_PALETTES.get(normalize_mood(mood_id), DEFAULT_PALETTES["conversational"]))


def hex_to_ass_color(value: str, alpha: int = 0) -> str:
    """#RRGGBB -> &HAABBGGRR."""
    value = (value or "#FFFFFF").strip().lstrip("#")
    if len(value) != 6:
        value = "FFFFFF"
    try:
        r = int(value[0:2], 16)
        g = int(value[2:4], 16)
        b = int(value[4:6], 16)
    except ValueError:
        r = g = b = 255
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def format_ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ")
    text = text.replace("{", "(").replace("}", ")")
    text = text.replace("\\", "/")
    return re.sub(r"\s+", " ", text).strip()


def _synthesize_words(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Distribute segment text evenly when the model gave no word timestamps."""
    words: list[dict[str, Any]] = []
    for segment in segments:
        text = str(segment.get("text", "")).strip()
        if not text:
            continue
        tokens = text.split()
        if not tokens:
            continue
        start = float(segment["start"])
        end = float(segment["end"])
        span = max(0.05, end - start)
        weights = [max(1, len(token)) for token in tokens]
        total_weight = sum(weights)
        cursor = start
        for token, weight in zip(tokens, weights):
            duration = span * weight / total_weight
            words.append(
                {
                    "start": round(cursor, 3),
                    "end": round(cursor + duration, 3),
                    "word": token,
                    "probability": 0.0,
                }
            )
            cursor += duration
    return words


def collect_words(segments: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for segment in segments:
        if float(segment["end"]) <= start or float(segment["start"]) >= end:
            continue
        for word in segment.get("words") or []:
            w_start = float(word.get("start", segment["start"]))
            w_end = float(word.get("end", segment["end"]))
            if w_start < start - 0.05 or w_start >= end:
                continue
            words.append(
                {
                    "start": max(start, w_start) - start,
                    "end": min(end, max(w_end, w_start + 0.06)) - start,
                    "word": str(word.get("word", "")).strip(),
                    "probability": float(word.get("probability", 0.0) or 0.0),
                }
            )
    if not words:
        synthesized = _synthesize_words([s for s in segments if float(s["end"]) > start and float(s["start"]) < end])
        for word in synthesized:
            absolute_start = float(word["start"])
            absolute_end = float(word["end"])
            word["start"] = max(0.0, absolute_start - start)
            word["end"] = max(word["start"] + 0.06, min(end, absolute_end) - start)
        words = synthesized
    words = [w for w in words if w["word"]]
    words.sort(key=lambda w: w["start"])
    return words


def group_words(words: list[dict[str, Any]], style: SubtitleStyle) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    chars = 0

    def flush() -> None:
        nonlocal current, chars
        if current:
            groups.append(current)
            current = []
            chars = 0

    for word in words:
        token = escape_ass_text(word["word"])
        if not token:
            continue
        extra = len(token) + (1 if current else 0)
        pause = word["start"] - current[-1]["end"] if current else 0.0
        if current and (
            len(current) >= style.max_words
            or chars + extra > style.max_chars
            or pause > 0.7
        ):
            flush()
        current.append({**word, "text": token})
        chars += extra
        if _PUNCT_BREAK.search(token) and len(current) >= 2:
            flush()
    flush()

    # Prevent zero-length or inverted groups.
    for group in groups:
        for i, word in enumerate(group):
            if word["end"] <= word["start"]:
                word["end"] = word["start"] + 0.12
            if i + 1 < len(group) and word["end"] > group[i + 1]["start"]:
                word["end"] = max(word["start"] + 0.06, group[i + 1]["start"])
        if group:
            group[-1]["end"] = max(group[-1]["start"] + 0.12, group[-1]["end"])
    return groups


def _scale_for(play_res_y: int) -> float:
    return max(0.7, min(1.8, play_res_y / _REFERENCE_HEIGHT))


def _alignment_and_pos(style: SubtitleStyle, play_res_x: int, play_res_y: int) -> tuple[int, int, int]:
    """Return (alignment, x, y) for the caption anchor."""
    scale = play_res_y / _REFERENCE_HEIGHT
    margin = max(90, min(play_res_y - 120, int(round(style.margin_v * scale))))
    x = play_res_x // 2
    if style.position == "top":
        return 8, x, max(60, margin)
    if style.position == "middle":
        return 5, x, play_res_y // 2
    if style.position == "lower_middle":
        # Lower-middle safe area: clear of the top UI and the bottom controls.
        return 5, x, int(play_res_y * 0.62)
    return 2, x, play_res_y - margin


def _entrance_tags(style: SubtitleStyle) -> str:
    animation = normalize_animation(style.animation)
    ms = max(40, int(style.animation_ms))
    if animation == "pop":
        return f"\\fscx108\\fscy108\\t(0,{ms},\\fscx100\\fscy100)"
    if animation == "scale":
        return f"\\fscx132\\fscy132\\t(0,{ms},\\fscx100\\fscy100)"
    if animation == "bounce":
        half = max(30, ms // 2)
        return f"\\t(0,{half},\\fscx116\\fscy116)\\t({half},{ms},\\fscx100\\fscy100)"
    if animation == "shake":
        third = max(30, ms // 3)
        return (
            f"\\frz2\\t(0,{third},\\frz-2)\\t({third},{2 * third},\\frz2)"
            f"\\t({2 * third},{ms},\\frz0)"
        )
    return ""


def _group_entrance_tags(style: SubtitleStyle, x: int, y: int) -> str:
    animation = normalize_animation(style.animation)
    ms = max(40, int(style.animation_ms))
    if animation == "slide":
        return f"\\move({x},{y + max(36, y // 18)},{x},{y},0,{ms})"
    if animation == "fade":
        return f"\\fad({ms},0)"
    return ""


def _emphasis_tokens(style: SubtitleStyle) -> set[str]:
    if not style.emphasis_highlight:
        return set()
    tokens: set[str] = set()
    for phrase in style.emphasis_phrases or []:
        tokens.update(_TOKEN_RE.findall(str(phrase).lower()))
    for word in style.emphasis_words or []:
        tokens.update(_TOKEN_RE.findall(str(word).lower()))
    return tokens


def _is_emphasis(token: str, emphasis: set[str]) -> bool:
    if not emphasis:
        return False
    parts = _TOKEN_RE.findall(token.lower())
    return any(part in emphasis for part in parts)


def build_ass(
    segments: list[dict[str, Any]],
    *,
    start: float,
    end: float,
    style: SubtitleStyle,
    clip_duration: float | None = None,
    play_res_x: int = PLAY_RES_X,
    play_res_y: int = PLAY_RES_Y,
) -> str:
    play_res_x = max(16, int(play_res_x))
    play_res_y = max(16, int(play_res_y))
    duration = clip_duration if clip_duration is not None else max(0.1, end - start)

    scale = _scale_for(play_res_y)
    font_size = max(18, int(round(style.size * scale)))
    outline_width = max(0.0, round(style.outline_width * scale, 2))
    shadow = max(0.0, round(style.shadow * scale, 2))
    margin_scale = play_res_y / _REFERENCE_HEIGHT
    style_margin = max(0, int(round(style.margin_v * margin_scale)))
    side_margin = max(24, int(round(play_res_x * 0.06)))

    text_color = hex_to_ass_color(style.text_color)
    highlight = hex_to_ass_color(style.highlight_color)
    emphasis_color = hex_to_ass_color(style.emphasis_color)
    outline = hex_to_ass_color(style.outline_color)
    alignment, x, y = _alignment_and_pos(style, play_res_x, play_res_y)
    bold = -1 if style.bold else 0

    # BorderStyle 4 draws a filled box behind the text. Solid uses an opaque
    # background, semi uses 50% alpha. The historical no-background path keeps
    # BorderStyle 1 and the original BackColour so existing renders are
    # unchanged.
    background = style.background if style.background in ("none", "solid", "semi") else "none"
    if background == "none":
        border_style = 1
        ass_outline = outline_width
        ass_shadow = shadow if style.shadow_enabled else 0.0
        back_color = "&H78000000"
    else:
        border_style = 4
        ass_outline = max(8.0, round(font_size * 0.16, 2))
        ass_shadow = 0.0
        back_color = hex_to_ass_color(style.background_color, alpha=0x00 if background == "solid" else 0x80)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{style.font.replace(',', ' ')},{font_size},{text_color},&H000000FF,{outline},{back_color},{bold},0,0,0,100,100,{style.spacing:.1f},0,{border_style},{ass_outline:.2f},{ass_shadow:.2f},{alignment},{side_margin},{side_margin},{style_margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    if not style.captions_enabled:
        return header

    words = collect_words(segments, start, end)
    groups = group_words(words, style)
    emphasis = _emphasis_tokens(style)
    animation = normalize_animation(style.animation)
    per_word_entrance = animation in _PER_WORD_ANIMATIONS and style.word_pop
    group_entrance = _group_entrance_tags(style, x, y)
    exit_ms = max(0, int(style.exit_ms))

    lines: list[str] = []
    for group in groups:
        if not group:
            continue
        group_start = group[0]["start"]
        group_end = group[-1]["end"]
        if group_end <= 0 or group_start >= duration:
            continue

        for index, active in enumerate(group):
            event_start = active["start"] if index > 0 else max(0.0, group_start - 0.04)
            event_end = group[index + 1]["start"] if index + 1 < len(group) else group_end
            event_end = max(event_start + 0.06, min(event_end, duration))
            if event_end <= event_start:
                continue

            parts: list[str] = []
            visible = range(len(group)) if style.sentence_mode else range(index + 1)
            for word_index in visible:
                word = group[word_index]
                token = word["text"].upper() if style.uppercase else word["text"]
                spoken = word_index <= index
                if spoken:
                    color = emphasis_color if _is_emphasis(word["text"], emphasis) else highlight
                else:
                    color = text_color
                tags = f"\\c{color}"
                if spoken and _is_emphasis(word["text"], emphasis):
                    tags += "\\b1"
                parts.append(f"{{{tags}}}{token}")

            line_tags = f"\\an{alignment}\\pos({x},{y})"
            if index == 0 and group_entrance:
                line_tags += group_entrance
            if per_word_entrance and (not style.sentence_mode or index == 0):
                line_tags += _entrance_tags(style)

            # Smooth exit on the final event of a group. ``\fad`` also handles
            # the fade-in animation, so combine the two when the group is a
            # single word.
            is_last = index + 1 == len(group)
            if exit_ms and animation != "none" and is_last:
                if index == 0 and animation == "fade":
                    line_tags += f"\\fad({max(40, int(style.animation_ms))},{exit_ms})"
                else:
                    line_tags += f"\\fad(0,{exit_ms})"

            text = " ".join(parts)
            lines.append(
                f"Dialogue: 0,{format_ass_time(event_start)},{format_ass_time(event_end)},Default,,0,0,0,,{{{line_tags}}}{text}"
            )

    return header + "\n".join(lines) + ("\n" if lines else "")


def write_ass(
    segments: list[dict[str, Any]],
    *,
    start: float,
    end: float,
    style: SubtitleStyle,
    output_path: Path,
    play_res_x: int = PLAY_RES_X,
    play_res_y: int = PLAY_RES_Y,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    content = build_ass(
        segments,
        start=start,
        end=end,
        style=style,
        play_res_x=play_res_x,
        play_res_y=play_res_y,
    )
    output_path.write_text(content, encoding="utf-8")
    return output_path


def available_fonts() -> list[str]:
    """Common caption fonts, filtered to what FFmpeg/libass can usually find."""
    return [
        "Arial",
        "Arial Black",
        "Arial Narrow",
        "Impact",
        "Verdana",
        "Tahoma",
        "Trebuchet MS",
        "Georgia",
        "Times New Roman",
        "Segoe UI",
        "Consolas",
        "Courier New",
        "Comic Sans MS",
    ]
