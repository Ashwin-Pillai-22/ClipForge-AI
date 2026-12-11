"""Scoring, snapping and de-duplication tests."""

from __future__ import annotations

from app.services.clip_ranker import (
    WEIGHTS,
    jaccard,
    rank_candidates,
    score_breakdown,
    score_candidate,
    snap_to_segment,
    transcript_for_range,
)

SEGMENTS = [
    {"start": 0.0, "end": 5.0, "text": "This is the first sentence of the story."},
    {"start": 5.0, "end": 10.0, "text": "Then the second part explains the problem."},
    {"start": 10.0, "end": 15.0, "text": "Finally we reveal the practical solution."},
    {"start": 15.0, "end": 20.0, "text": "That is why this moment stands alone."},
]


def test_weights_are_transparent_and_sum_to_one():
    assert set(WEIGHTS) == {"hook", "emotion", "standalone", "value", "story", "pacing"}
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9


def test_snap_to_segment_uses_nearest_boundary():
    start, end, warnings = snap_to_segment(0.6, 19.4, SEGMENTS)
    assert start == 0.0
    assert end == 20.0
    assert isinstance(warnings, list)


def test_snap_reports_misaligned_boundaries():
    _start, _end, warnings = snap_to_segment(2.4, 17.6, SEGMENTS, tolerance=0.5)
    assert any("Start does not align" in warning for warning in warnings)
    assert any("End does not align" in warning for warning in warnings)


def test_transcript_for_range_only_includes_overlapping_segments():
    text = transcript_for_range(SEGMENTS, 4.0, 9.5)
    assert "first sentence" in text
    assert "second part" in text
    assert "Finally" not in text


def test_score_candidate_blends_llm_and_measurable_signals():
    candidate = {
        "start": 0.0,
        "end": 20.0,
        "title": "A complete story",
        "hook": "The surprising opening line",
        "description": "A short description",
        "category": "story",
        "reason": "Complete arc with a payoff",
        "llm_scores": {
            "hook": 90,
            "emotion": 80,
            "standalone": 85,
            "value": 75,
            "story": 88,
            "pacing": 70,
        },
    }
    clip = score_candidate(candidate, SEGMENTS, min_sec=15, max_sec=30)
    assert clip is not None
    assert clip.duration == 20.0
    assert 0 <= clip.composite_score <= 100
    for key in WEIGHTS:
        assert 0 <= clip.scores[key] <= 100
    assert clip.scores["composite"] == clip.composite_score
    # The hook bonus is applied to the subjective hook score.
    assert clip.scores["hook"] > 90


def test_score_candidate_rejects_too_short_ranges():
    candidate = {
        "start": 0.0,
        "end": 2.0,
        "title": "Too short",
        "llm_scores": {},
    }
    assert score_candidate(candidate, SEGMENTS, min_sec=20, max_sec=60) is None


def test_rank_candidates_dedupes_overlaps_and_sorts_by_time():
    def candidate(start: float, end: float, title: str) -> dict:
        return {
            "start": start,
            "end": end,
            "title": title,
            "hook": "hook",
            "reason": "reason",
            "llm_scores": {"hook": 70, "emotion": 70, "standalone": 70, "value": 70, "story": 70, "pacing": 70},
        }

    candidates = [candidate(0, 20, "First"), candidate(1, 21, "Duplicate"), candidate(100, 120, "Later")]
    segments = [
        {"start": 0, "end": 20, "text": "First moment text with enough words to stand alone."},
        {"start": 100, "end": 120, "text": "A completely different later moment in the video."},
    ]
    ranked = rank_candidates(candidates, segments, min_sec=15, max_sec=30, max_clips=5)
    assert len(ranked) == 2
    assert [clip.title for clip in ranked] == ["First", "Later"]
    assert ranked[0].start <= ranked[1].start


def test_jaccard_is_one_for_identical_text():
    assert jaccard("hello world", "hello world") == 1.0
    assert jaccard("hello world", "different text") == 0.0


def test_score_breakdown_reports_weights_and_contributions():
    clip = score_candidate(
        {
            "start": 0,
            "end": 20,
            "title": "Breakdown",
            "hook": "hook",
            "reason": "reason",
            "llm_scores": {key: 60 for key in WEIGHTS},
        },
        SEGMENTS,
        min_sec=15,
        max_sec=30,
    )
    assert clip is not None
    rows = score_breakdown(clip)
    assert len(rows) == len(WEIGHTS)
    for row in rows:
        assert row["weight"] == WEIGHTS[row["key"]]
        assert row["weighted"] == round(row["value"] * row["weight"], 2)
