"""Repeatable baseline-vs-current replay on the shipped E2E sample."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.clip_ranker import rank_candidates_with_diagnostics

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_TRANSCRIPT_PATH = (
    _PROJECT_ROOT / "backend" / "storage" / "transcripts" / "prj_e887e9730b7646e5a75875e6.json"
)
_REPORT_PATH = _PROJECT_ROOT / "assets" / "e2e_report.json"


def _segment(start: float, end: float, text: str) -> dict[str, Any]:
    words = text.split()
    step = (end - start) / max(1, len(words))
    return {
        "start": start,
        "end": end,
        "text": text,
        "words": [
            {
                "start": round(start + index * step, 3),
                "end": round(start + (index + 1) * step, 3),
                "word": word,
            }
            for index, word in enumerate(words)
        ],
    }


def _real_segments() -> list[dict[str, Any]]:
    return json.loads(_TRANSCRIPT_PATH.read_text(encoding="utf-8"))["segments"]


def _baseline_candidate() -> dict[str, Any]:
    clip = json.loads(_REPORT_PATH.read_text(encoding="utf-8"))["clips"][0]
    return {
        "start": clip["start"],
        "end": clip["end"],
        "title": clip["title"],
        "hook": clip["hook"],
        "description": clip["description"],
        "category": clip["category"],
        "reason": clip["reason"],
        "transcript": clip["transcript"],
        "llm_scores": {
            key: clip["scores_json"][key]
            for key in ("hook", "emotion", "standalone", "value", "story", "pacing")
        },
    }


def _weak_candidates() -> list[dict[str, Any]]:
    dimensions = {key: 95 for key in ("hook", "emotion", "standalone", "value", "story", "pacing")}
    return [
        {
            "start": 100.0,
            "end": 105.0,
            "title": "Screaming",
            "hook": "AH AH AH",
            "reason": "Loud reaction",
            "category": "reaction",
            "transcript": "AH AH AH AH",
            "llm_scores": dimensions,
            "media_signals": {"audio_peak": 0.96, "audio_energy": 0.9},
        },
        {
            "start": 106.0,
            "end": 110.0,
            "title": "Silence",
            "hook": "",
            "reason": "",
            "category": "other",
            "transcript": "uh",
            "llm_scores": {key: 90 for key in dimensions},
            "media_signals": {"audio_peak": 0.04},
        },
    ]


def test_real_baseline_proposal_survives_strict_review() -> None:
    candidate = _baseline_candidate()
    old, _ = rank_candidates_with_diagnostics(
        [candidate], _real_segments(), min_sec=20, max_sec=60, max_clips=3, review=False
    )
    new, diagnostics = rank_candidates_with_diagnostics(
        [candidate],
        _real_segments(),
        min_sec=20,
        max_sec=60,
        max_clips=3,
        review=True,
        reject_weak=True,
    )

    assert old and new
    assert old[0].title == new[0].title == candidate["title"]
    assert abs(new[0].composite_score - old[0].composite_score) <= 5.0
    assert new[0].decision["recommendation"] == "keep"
    assert diagnostics[0]["decision"] == "keep"


def test_strict_review_removes_low_value_proposals_kept_by_old_scoring() -> None:
    baseline = _baseline_candidate()
    weak = _weak_candidates()
    segments = _real_segments() + [
        _segment(100.0, 105.0, weak[0]["transcript"]),
        _segment(106.0, 110.0, weak[1]["transcript"]),
    ]
    candidates = [baseline, *weak]

    old, _ = rank_candidates_with_diagnostics(
        candidates, segments, min_sec=4, max_sec=60, max_clips=3, review=False
    )
    new, diagnostics = rank_candidates_with_diagnostics(
        candidates, segments, min_sec=4, max_sec=60, max_clips=3, review=True, reject_weak=True
    )

    assert len(old) == 3
    assert [clip.title for clip in new] == [baseline["title"]]

    rejected_reasons = [
        row["evaluation"]["rejection_reasons"]
        for row in diagnostics
        if row["decision"] == "reject" and "evaluation" in row
    ]
    assert any("loud_without_content" in reasons for reasons in rejected_reasons)
    assert any("silence_without_content" in reasons for reasons in rejected_reasons)
