from __future__ import annotations

from sqlalchemy import select

from app.db.models import MomentDecisionEvent
from app.db.session import init_db, session_scope
from app.services.clip_ranker import rank_candidates_with_diagnostics, score_candidate
from app.services.decision_log import record_decision_event
from app.services.live.chat_pulse import ChatMessage, ChatPulseDetector
from app.services.moment_intelligence import (
    evaluate_moment,
    extract_moment_features,
    refine_boundaries,
    review_live_pulse,
)


def _segment(
    start: float,
    end: float,
    text: str,
    *,
    word_start: float | None = None,
    word_end: float | None = None,
) -> dict:
    words = text.split()
    speech_start = start if word_start is None else word_start
    speech_end = end if word_end is None else word_end
    step = (speech_end - speech_start) / max(1, len(words))
    return {
        "start": start,
        "end": end,
        "text": text,
        "words": [
            {
                "start": round(speech_start + index * step, 3),
                "end": round(speech_start + (index + 1) * step, 3),
                "word": word,
            }
            for index, word in enumerate(words)
        ],
    }


def _candidate(title: str, start: float, end: float, text: str, **extra) -> dict:
    return {
        "title": title,
        "start": start,
        "end": end,
        "transcript": text,
        "hook": "A clear opening",
        "reason": "The gag lands and the reaction completes the story.",
        "category": "funny",
        "llm_scores": {
            "hook": 82,
            "emotion": 84,
            "standalone": 80,
            "value": 76,
            "story": 78,
            "pacing": 80,
        },
        **extra,
    }


def test_quiet_funny_line_outscores_loud_meaningless_noise() -> None:
    quiet_text = "I told him the microphone was off and he kept narrating his entire breakfast in dramatic detail."
    loud_text = "AH AH AH AH"
    segments = [_segment(0, 8, quiet_text), _segment(12, 17, loud_text)]
    quiet = _candidate("Quiet punchline", 0, 8, quiet_text)
    loud = _candidate(
        "Screaming",
        12,
        17,
        loud_text,
        media_signals={"audio_peak": 0.96, "audio_energy": 0.9},
        llm_scores={key: 95 for key in ("hook", "emotion", "standalone", "value", "story", "pacing")},
    )

    quiet_eval = evaluate_moment(quiet, segments)
    loud_eval = evaluate_moment(loud, segments)

    assert quiet_eval.signals["overall"] > loud_eval.signals["overall"]
    assert "loud_without_content" in loud_eval.rejection_reasons
    assert "low_substance" in loud_eval.rejection_reasons
    assert loud_eval.recommendation == "reject"

    ranked, diagnostics = rank_candidates_with_diagnostics(
        [loud, quiet], segments, min_sec=4, max_sec=10, reject_weak=True
    )
    assert [clip.title for clip in ranked] == ["Quiet punchline"]
    rejected = [row for row in diagnostics if row["decision"] == "reject"]
    assert any("loud_without_content" in str(row.get("evaluation", {})) for row in rejected)


def test_missing_chat_and_facecam_are_neutral_not_penalties() -> None:
    text = "Wait, he actually did it. I did not expect that outcome at all."
    segments = [_segment(0, 7, text)]
    candidate = _candidate("No chat", 0, 7, text)

    without_chat = evaluate_moment(candidate, segments)
    with_chat = evaluate_moment(
        {
            **candidate,
            "chat_signals": {
                "messages": 30,
                "velocity": 3.0,
                "velocity_score": 90,
                "participants": 8,
                "participant_score": 80,
                "keywords": 70,
                "keyword_score": 70,
                "top_author_share": 0.2,
                "conversation_diverse": True,
            },
        },
        segments,
    )

    assert without_chat.signals["chat_support"] == 50.0
    assert with_chat.signals["chat_support"] > without_chat.signals["chat_support"]
    assert without_chat.features.media_signals == {}
    assert without_chat.recommendation in {"keep", "review"}


def test_boundary_refinement_trims_only_proven_dead_air() -> None:
    text = "This is the spoken setup and this is the spoken payoff"
    # Word timings prove that the first second and the final 1.4s are dead air.
    gappy_segments = [_segment(0, 9, text, word_start=1.0, word_end=7.6)]
    start, end, warnings = refine_boundaries(gappy_segments, 0.0, 8.5)
    assert start > 0.0
    assert end < 8.5
    assert end - start >= 2.0
    assert warnings

    # Without word-timestamp evidence, the requested boundaries stay untouched.
    tight_segments = [_segment(0, 9, text)]
    unchanged_start, unchanged_end, _ = refine_boundaries(tight_segments, 0.2, 8.2)
    assert unchanged_start == 0.2
    assert unchanged_end == 8.2


def test_strict_ranking_rejects_weak_candidate_but_keeps_distinct_nearby_moment() -> None:
    first_text = "That clutch play saved the game with insane timing at the very last second."
    near_text = "That insane clutch play saved the game with perfect timing at the last second."
    distinct_text = "The recipe needs three eggs and flour before anything else can happen."
    segments = [
        _segment(0, 6, first_text),
        _segment(6, 12, near_text),
        _segment(14, 20, distinct_text),
    ]
    candidates = [
        _candidate("First", 0, 6, first_text),
        _candidate("Near duplicate", 6, 12, near_text),
        _candidate("Distinct", 14, 20, distinct_text),
    ]
    ranked, diagnostics = rank_candidates_with_diagnostics(
        candidates, segments, min_sec=4, max_sec=10, reject_weak=False
    )

    titles = [clip.title for clip in ranked]
    assert "First" in titles
    assert "Near duplicate" not in titles
    assert "Distinct" in titles
    duplicate = next(row for row in diagnostics if row["title"] == "Near duplicate")
    assert "duplicate" in duplicate["reason"]


def test_single_author_reaction_burst_is_not_a_pulse() -> None:
    detector = ChatPulseDetector(window_sec=10, min_score=1, cooldown_sec=0, merge_sec=0)
    for index in range(20):
        detector.add(ChatMessage(at=index * 0.1, author="one-fan", text="lol lol wow"))
    score = detector.evaluate(2.0)
    assert score.should_emit is False
    assert score.discard_reason == "single_author_chat"
    assert score.conversation_diverse is False
    assert score.top_author_share > 0.6


def test_live_review_rejects_spam_and_loudness_without_corroboration() -> None:
    base = {"score": 88.0, "threshold": 65.0, "window_start": 0.0, "window_end": 20.0}
    spam = review_live_pulse(
        {
            **base,
            "signals": {
                "messages": 30,
                "unique_participants": 1,
                "top_author_share": 1.0,
                "keywords": 90,
                "velocity": 90,
                "keywords_hit": ["lol"],
            },
        }
    )
    loud = review_live_pulse(
        {
            **base,
            "signals": {
                "messages": 0,
                "media_signals": {"audio_peak": 0.94},
                "keywords": 0,
                "velocity": 0,
            },
        }
    )
    cross_signal = review_live_pulse(
        {
            **base,
            "signals": {
                "messages": 20,
                "unique_participants": 8,
                "top_author_share": 0.25,
                "keywords": 80,
                "velocity": 80,
                "keywords_hit": ["clutch", "insane", "no way"],
                "media_signals": {"audio_peak": 0.82, "voice_activity": 0.75},
                "peak_at": 18.25,
            },
        }
    )

    assert "single_author_chat" in spam["reasons"]
    assert spam["accepted"] is False
    assert "loud_without_content" in loud["reasons"]
    assert loud["accepted"] is False
    assert cross_signal["accepted"] is True
    assert cross_signal["cross_signal"] is True
    assert cross_signal["anchor"] == 18.25


def test_decision_events_are_append_only_and_preserve_context() -> None:
    init_db()
    event_id = record_decision_event(
        event_type="timing_adjusted",
        decision="edited",
        source="user",
        clip_id="clip_test",
        before={"start": 10.0, "end": 30.0},
        after={"start": 12.0, "end": 29.0},
    )
    assert event_id is not None
    with session_scope() as db:
        row = db.get(MomentDecisionEvent, event_id)
        assert row is not None
        assert row.event_type == "timing_adjusted"
        assert row.before_json["start"] == 10.0
        assert row.after_json["end"] == 29.0
        assert len(db.execute(select(MomentDecisionEvent.id)).scalars().all()) >= 1


def test_score_candidate_reports_review_decision() -> None:
    text = "Nobody expected the answer, but he explained it perfectly and the ending paid off."
    segments = [_segment(0, 8, text)]
    clip = score_candidate(_candidate("Explained", 0, 8, text), segments, min_sec=4, max_sec=10)
    assert clip is not None
    assert clip.decision["recommendation"] in {"keep", "review", "reject"}
    assert "overall" in clip.decision["signals"]
    assert "substance" in clip.decision["signals"]
