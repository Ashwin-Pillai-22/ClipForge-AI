"""Timestamp, chunking and reframe-expression tests."""

from __future__ import annotations

from app.services.face_tracker import piecewise_linear_expr
from app.services.moment_detector import build_chunks
from app.services.subtitle_generator import (
    SubtitleStyle,
    collect_words,
    format_ass_time,
    group_words,
)

SEGMENTS = [
    {
        "start": 10.0,
        "end": 12.0,
        "text": "Hello there friends",
        "words": [
            {"start": 10.0, "end": 10.4, "word": "Hello"},
            {"start": 10.4, "end": 10.9, "word": "there"},
            {"start": 10.9, "end": 11.5, "word": "friends"},
        ],
    },
    {
        "start": 12.0,
        "end": 14.0,
        "text": "Welcome back again",
        "words": [
            {"start": 12.0, "end": 12.5, "word": "Welcome"},
            {"start": 12.5, "end": 13.0, "word": "back"},
            {"start": 13.0, "end": 13.6, "word": "again"},
        ],
    },
]


def test_format_ass_time_handles_hours_and_centiseconds():
    assert format_ass_time(0) == "0:00:00.00"
    assert format_ass_time(61.239) == "0:01:01.24"
    assert format_ass_time(3661.234) == "1:01:01.23"


def test_collect_words_rebases_to_clip_time_and_clips_bounds():
    words = collect_words(SEGMENTS, start=10.0, end=13.0)
    assert words
    assert words[0]["start"] == 0.0
    assert words[0]["word"] == "Hello"
    assert all(0 <= word["start"] <= 3.0 for word in words)
    assert all(word["end"] <= 3.0 for word in words)
    # "again" starts at 13.0 which is outside [10, 13)
    assert all(word["word"] != "again" for word in words)


def test_collect_words_synthesizes_timestamps_when_missing():
    segments = [{"start": 100.0, "end": 104.0, "text": "one two three four"}]
    words = collect_words(segments, start=100.0, end=104.0)
    assert [word["word"] for word in words] == ["one", "two", "three", "four"]
    assert words[0]["start"] == 0.0
    assert words[-1]["end"] <= 4.0
    assert all(word["end"] > word["start"] for word in words)


def test_group_words_respects_max_words_and_punctuation():
    style = SubtitleStyle(max_words=3, max_chars=100)
    segments = [
        {
            "start": 0.0,
            "end": 3.0,
            "text": "One two. Three four five.",
            "words": [
                {"start": 0.0, "end": 0.4, "word": "One"},
                {"start": 0.4, "end": 0.8, "word": "two."},
                {"start": 0.8, "end": 1.2, "word": "Three"},
                {"start": 1.2, "end": 1.6, "word": "four"},
                {"start": 1.6, "end": 2.0, "word": "five."},
            ],
        }
    ]
    groups = group_words(collect_words(segments, 0.0, 3.0), style)
    assert groups
    assert all(len(group) <= style.max_words for group in groups)
    assert groups[0][-1]["word"] == "two."


def test_build_chunks_covers_every_segment_and_has_context():
    segments = [
        {"start": float(i), "end": float(i + 1), "text": f"Segment number {i} with some words."}
        for i in range(30)
    ]
    chunks = build_chunks(segments, max_chars=200, max_seconds=10, overlap_seconds=3)
    assert len(chunks) > 1
    covered = [segment for chunk in chunks for segment in chunk.segments]
    assert len(covered) == len(segments)
    assert chunks[1].context_segments
    assert chunks[0].index == 0


def test_piecewise_linear_expression_clamps_and_interpolates():
    expression = piecewise_linear_expr([(0.0, 100.0), (2.0, 500.0)], clamp_low=0, clamp_high=400)
    assert expression.startswith("max(0.00,min(400.00,")
    assert "if(lt(t,2.000)" in expression
    assert "t-0.000" in expression


def test_piecewise_linear_expression_single_point_is_clamped():
    assert piecewise_linear_expr([(0.0, -50.0)], clamp_low=0, clamp_high=100) == "0.00"
    assert piecewise_linear_expr([(0.0, 150.0)], clamp_low=0, clamp_high=100) == "100.00"
    assert piecewise_linear_expr([], clamp_low=0, clamp_high=200) == "100.00"
