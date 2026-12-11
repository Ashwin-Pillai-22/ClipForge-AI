"""Mood presets, reveal modes and aspect-aware ASS layout."""

from __future__ import annotations

from app.schemas.mood import MoodResult
from app.services.subtitle_generator import (
    MOOD_PRESETS,
    SubtitleStyle,
    build_ass,
    hex_to_ass_color,
)

SEGMENTS = [
    {
        "start": 0.0,
        "end": 2.0,
        "text": "This is absolutely insane!",
        "words": [
            {"start": 0.0, "end": 0.5, "word": "This"},
            {"start": 0.5, "end": 1.0, "word": "is"},
            {"start": 1.0, "end": 1.5, "word": "absolutely"},
            {"start": 1.5, "end": 2.0, "word": "insane!"},
        ],
    }
]


def _mood(mood_id: str) -> MoodResult:
    return MoodResult(mood=mood_id, confidence=0.9, source="llm", model="test")


def test_mood_preset_overrides_typography_and_animation():
    style = SubtitleStyle.from_settings({"mood_mode": "auto"}, mood=_mood("angry"))
    assert style.mood == "angry"
    assert style.animation == MOOD_PRESETS["angry"]["animation"]
    assert style.uppercase is True
    assert style.font == "Impact"
    assert style.highlight_color == "#EF4444"


def test_mood_is_ignored_when_mode_is_off():
    style = SubtitleStyle.from_settings({"mood_mode": "off", "caption_size": 62}, mood=_mood("funny"))
    assert style.mood == ""
    assert style.preset == "modern_podcast"
    # Without an explicit custom style the preset owns typography, so the
    # default payload cannot erase it.
    assert style.size == 64


def test_preset_applies_when_mood_is_off():
    style = SubtitleStyle.from_settings(
        {"mood_mode": "off", "caption_preset": "bold_viral", "caption_size": 62},
        mood=_mood("sad"),
    )
    assert style.preset == "bold_viral"
    assert style.size == 76
    assert style.uppercase is True
    assert style.highlight_color == "#FFD400"


def test_custom_style_overrides_mood_preset():
    style = SubtitleStyle.from_settings(
        {
            "mood_mode": "auto",
            "custom_caption_style": True,
            "caption_size": 100,
            "highlight_color": "#00FF00",
            "caption_animation": "shake",
        },
        mood=_mood("sad"),
    )
    assert style.size == 100
    assert style.highlight_color == "#00FF00"
    assert style.animation == "shake"


def test_explicit_animation_overrides_mood_animation():
    style = SubtitleStyle.from_settings({"caption_animation": "slide"}, mood=_mood("funny"))
    assert style.animation == "slide"


def test_word_mode_reveals_one_word_at_a_time():
    style = SubtitleStyle(animation="pop", word_pop=True, max_words=6, max_chars=80)
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    first = next(line for line in content.splitlines() if line.startswith("Dialogue:"))
    assert "This" in first
    assert "insane" not in first


def test_sentence_mode_reveals_the_whole_line_immediately():
    style = SubtitleStyle(sentence_mode=True, animation="fade", word_pop=False, max_words=6, max_chars=80)
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    first = next(line for line in content.splitlines() if line.startswith("Dialogue:"))
    assert "This" in first
    assert "insane!" in first
    # The first word is highlighted, the rest are not.
    assert hex_to_ass_color(style.highlight_color) in first
    assert hex_to_ass_color(style.text_color) in first


def test_captions_can_be_disabled():
    style = SubtitleStyle(captions_enabled=False)
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    assert "[Script Info]" in content
    assert "Dialogue:" not in content


def test_aspect_ratio_changes_play_resolution_and_scales_text():
    style = SubtitleStyle(size=64, margin_v=300)
    portrait = build_ass(SEGMENTS, start=0.0, end=2.0, style=style, play_res_x=1080, play_res_y=1920)
    square = build_ass(SEGMENTS, start=0.0, end=2.0, style=style, play_res_x=1080, play_res_y=1080)
    landscape = build_ass(SEGMENTS, start=0.0, end=2.0, style=style, play_res_x=1920, play_res_y=1080)
    assert "PlayResX: 1080\nPlayResY: 1920" in portrait
    assert "PlayResX: 1080\nPlayResY: 1080" in square
    assert "PlayResX: 1920\nPlayResY: 1080" in landscape
    # Smaller canvas height must not keep the 1920-sized font.
    assert ",64," in portrait
    assert ",64," not in square


def test_emphasis_words_use_the_emphasis_colour_when_spoken():
    style = SubtitleStyle(
        emphasis_words=["insane"],
        emphasis_color="#FF7A00",
        highlight_color="#FFFFFF",
        max_words=6,
        max_chars=80,
        animation="none",
    )
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    last = [line for line in content.splitlines() if line.startswith("Dialogue:")][-1]
    assert hex_to_ass_color("#FF7A00") in last
