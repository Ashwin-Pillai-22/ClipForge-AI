"""ASS subtitle generation tests."""

from __future__ import annotations

from app.services.subtitle_generator import (
    PLAY_RES_X,
    PLAY_RES_Y,
    SubtitleStyle,
    build_ass,
    escape_ass_text,
    hex_to_ass_color,
)

SEGMENTS = [
    {
        "start": 0.0,
        "end": 2.0,
        "text": "Make every word pop",
        "words": [
            {"start": 0.0, "end": 0.5, "word": "Make"},
            {"start": 0.5, "end": 1.0, "word": "every"},
            {"start": 1.0, "end": 1.5, "word": "word"},
            {"start": 1.5, "end": 2.0, "word": "pop"},
        ],
    }
]


def test_hex_to_ass_color_uses_bgr_order():
    assert hex_to_ass_color("#8B5CF6") == "&H00F65C8B"
    assert hex_to_ass_color("nope") == "&H00FFFFFF"


def test_escape_ass_text_removes_override_braces():
    assert escape_ass_text("hello {\\an8}world\nnext") == "hello (/an8)world next"


def test_build_ass_emits_one_event_per_word_with_highlight():
    style = SubtitleStyle(preset="modern_podcast", max_words=4, max_chars=40, word_pop=True)
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    assert "[Script Info]" in content
    assert f"PlayResX: {PLAY_RES_X}" in content
    assert f"PlayResY: {PLAY_RES_Y}" in content
    assert content.count("Dialogue:") == 4
    # First event highlights only the first word, later events highlight more.
    first_event = next(line for line in content.splitlines() if line.startswith("Dialogue:"))
    assert "Make" in first_event
    assert "&H00F65C8B" in first_event
    # The pop animation appears on the first event of a group.
    assert "\\fscx108" in first_event


def test_build_ass_uppercases_and_uses_custom_highlight():
    style = SubtitleStyle(preset="bold_viral", uppercase=True, max_words=4, max_chars=40, highlight_color="#FFD400")
    content = build_ass(SEGMENTS, start=0.0, end=2.0, style=style)
    assert "MAKE" in content
    assert "&H0000D4FF" in content  # BGR of #FFD400
    assert "make" not in content


def test_build_ass_synthesizes_captions_without_word_timestamps():
    segments = [{"start": 5.0, "end": 8.0, "text": "No word timestamps here"}]
    style = SubtitleStyle(max_words=3, max_chars=40)
    content = build_ass(segments, start=5.0, end=8.0, style=style)
    assert content.count("Dialogue:") >= 1
    assert "timestamps" in content


def test_build_ass_skips_words_outside_the_clip():
    content = build_ass(SEGMENTS, start=10.0, end=12.0, style=SubtitleStyle())
    assert "Dialogue:" not in content
