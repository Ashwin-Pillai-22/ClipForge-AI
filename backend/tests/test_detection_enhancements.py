from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.schemas.live import LiveConfig
from app.schemas.project import AnalysisSettings
from app.services import feedback as feedback_service
from app.services import moment_detector as moment_detector_module
from app.services.clip_ranker import rank_candidates, score_candidate
from app.services.detection_config import (
    classify_potential,
    resolve_sensitivity_level,
    tuning_for,
)
from app.services.feedback import FeedbackProfile
from app.services.live.chat_monitor import LiveChatMonitor
from app.services.live.chat_pulse import ChatPulseDetector
from app.services.live.live_signals import LiveSignalSampler
from app.services.live.manager import LiveStreamManager, _normalize_live_config
from app.services.live.rolling_buffer import Segment
from app.services.media_signals import MediaSignalProfile
from app.services.moment_detector import TranscriptChunk, detect_moments


def test_recorded_sensitivity_alias_maps_to_explicit_level() -> None:
    assert resolve_sensitivity_level("low") == "low"
    assert resolve_sensitivity_level({"sensitivity_level": "HIGH"}) == "high"
    assert resolve_sensitivity_level({"sensitivity": 0.85}) == "high"
    assert resolve_sensitivity_level({"sensitivity": 0.2}) == "low"
    assert resolve_sensitivity_level(None) == "balanced"


def test_detection_tuning_increases_candidate_capacity_with_sensitivity() -> None:
    low = tuning_for("low")
    balanced = tuning_for("balanced")
    high = tuning_for("high")

    assert low.candidate_multiplier < balanced.candidate_multiplier < high.candidate_multiplier
    assert low.candidate_cap < balanced.candidate_cap < high.candidate_cap
    assert low.overlap_max < balanced.overlap_max < high.overlap_max
    assert low.min_duration_scale > balanced.min_duration_scale > high.min_duration_scale


def test_normalize_live_config_backfills_legacy_numeric_sensitivity() -> None:
    assert _normalize_live_config({"sensitivity": 0.85})["sensitivity_level"] == "high"
    assert _normalize_live_config({"sensitivity": 0.2})["sensitivity_level"] == "low"
    assert _normalize_live_config(
        {"sensitivity_level": "high", "sensitivity": 0.1}
    )["sensitivity_level"] == "high"


def test_live_gate_low_rejects_weak_media_only_moment_high_accepts() -> None:
    low = ChatPulseDetector(
        sensitivity=0.5,
        min_score=65,
        sensitivity_level="low",
        cooldown_sec=0,
        merge_sec=0,
    )
    high = ChatPulseDetector(
        sensitivity=0.5,
        min_score=65,
        sensitivity_level="high",
        cooldown_sec=0,
        merge_sec=0,
    )
    media = {"voice_activity": 0.4}

    low_score = low.evaluate(1_000.0, media_signals=media)
    high_score = high.evaluate(1_000.0, media_signals=media)

    assert not low_score.should_emit
    assert low_score.discard_reason is not None
    assert high_score.should_emit
    assert high_score.potential in {"high", "medium"}
    assert "voice_activity" in high_score.triggered_signals


def test_live_high_sensitivity_accepts_strong_cross_signal_moment() -> None:
    detector = ChatPulseDetector(
        sensitivity=0.5,
        min_score=65,
        sensitivity_level="high",
        cooldown_sec=0,
        merge_sec=0,
    )
    score = detector.evaluate(
        1_000.0,
        media_signals={"audio_energy": 0.8, "voice_activity": 0.8, "scene_change": 0.8},
    )

    assert score.should_emit
    assert score.score >= 80
    assert score.potential == "high"
    assert {"audio_energy", "voice_activity", "scene_change"} <= set(score.triggered_signals)


def test_potential_classification_thresholds() -> None:
    assert classify_potential(90).value == "high"
    assert classify_potential(72).value == "medium"
    assert classify_potential(40).value == "low"


def test_signal_aware_timing_expands_context_and_snaps_to_segment_boundary() -> None:
    runtime = SimpleNamespace(config={"buffer_seconds": 120.0}, buffer=None)
    signals = {"media_signals": {"context_shift": 0.8, "audio_peak": 0.9}}
    pre, post = LiveStreamManager._adjust_window_for_signals(
        runtime, 20.0, 10.0, signals, "auto"
    )
    assert pre == pytest.approx(26.0)
    assert post == pytest.approx(14.5)

    segments = [
        Segment(path=Path("a.ts"), start=60.0, end=90.0, index=0),
        Segment(path=Path("b.ts"), start=90.0, end=120.0, index=1),
        Segment(path=Path("c.ts"), start=120.0, end=150.0, index=2),
    ]
    snapped_runtime = SimpleNamespace(
        buffer=SimpleNamespace(segments=lambda complete_only=True: segments)
    )
    start, end = LiveStreamManager._snap_window_to_segments(snapped_runtime, 91.0, 111.0)
    assert (start, end) == (90.0, 120.0)


def test_ranker_rejects_heavy_overlap_but_keeps_distinct_moments() -> None:
    segments = [
        {"start": 0.0, "end": 30.0, "text": "First speaker explains the setup with careful deliberate wording."},
        {"start": 30.0, "end": 60.0, "text": "Completely unrelated celebration erupts after the sudden surprise reveal."},
    ]
    scores = {key: 60.0 for key in ("hook", "emotion", "standalone", "value", "story", "pacing")}
    base = {
        "start": 0.0,
        "end": 30.0,
        "title": "First beat",
        "hook": "The setup starts here",
        "description": "A complete opening exchange.",
        "reason": "It stands alone.",
        "category": "story",
        "llm_scores": scores,
        "media_signals": {},
    }
    overlapping = {**base, "start": 2.0, "end": 32.0, "title": "Almost identical"}
    distinct = {**base, "start": 30.0, "end": 60.0, "title": "Different beat"}

    heavy = rank_candidates(
        [base, overlapping], segments, sensitivity_level="high", max_clips=5
    )
    separated = rank_candidates(
        [base, distinct], segments, sensitivity_level="high", max_clips=5
    )
    assert len(heavy) == 1
    assert len(separated) == 2


def test_recorded_candidate_budget_and_signal_prompt_scale_with_sensitivity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [
        TranscriptChunk(
            index=0,
            start=0.0,
            end=30.0,
            segments=[{"start": 0.0, "end": 30.0, "text": "Opening exchange."}],
        ),
        TranscriptChunk(
            index=1,
            start=30.0,
            end=60.0,
            segments=[{"start": 30.0, "end": 60.0, "text": "Later reaction."}],
        ),
    ]
    monkeypatch.setattr(moment_detector_module, "build_chunks", lambda _segments: chunks)

    class FakeProvider:
        name = "fake"
        model = "fake-model"

        def __init__(self) -> None:
            self.prompts: list[str] = []

        def complete_json(self, _system: str, prompt: str, **_kwargs):
            self.prompts.append(prompt)
            start, end = (1.0, 29.0) if len(self.prompts) == 1 else (31.0, 59.0)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "clips": [
                            {
                                "start": start,
                                "end": end,
                                "title": "Candidate",
                                "hook": "Opening line",
                                "description": "Summary",
                                "reason": "Strong standalone beat",
                                "category": "reaction",
                            }
                        ]
                    }
                )
            )

    def run(level: str) -> FakeProvider:
        provider = FakeProvider()
        detect_moments(
            [{"start": 0.0, "end": 60.0, "text": "Transcript placeholder."}],
            provider=provider,  # type: ignore[arg-type]
            max_clips=6,
            sensitivity_level=level,
        )
        return provider

    low = run("low")
    high = run("high")
    assert "up to 3 distinct candidates" in low.prompts[0]
    assert "up to 7 distinct candidates" in high.prompts[0]


def test_recorded_detection_injects_measured_media_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk = TranscriptChunk(
        index=0,
        start=0.0,
        end=30.0,
        segments=[{"start": 0.0, "end": 30.0, "text": "The room goes silent."}],
    )
    monkeypatch.setattr(moment_detector_module, "build_chunks", lambda _segments: [chunk])

    class FakeProvider:
        name = "fake"
        model = "fake-model"

        def __init__(self) -> None:
            self.prompts: list[str] = []

        def complete_json(self, _system: str, prompt: str, **_kwargs):
            self.prompts.append(prompt)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "clips": [
                            {
                                "start": 1.0,
                                "end": 29.0,
                                "title": "Sudden silence",
                                "reason": "The shift is the payoff",
                                "category": "unexpected",
                            }
                        ]
                    }
                )
            )

    provider = FakeProvider()
    media = SimpleNamespace(signals_for=lambda _start, _end: {"audio_peak": 0.93})
    result = detect_moments(
        [{"start": 0.0, "end": 30.0, "text": "The room goes silent."}],
        provider=provider,  # type: ignore[arg-type]
        sensitivity_level="balanced",
        media_profile=media,  # type: ignore[arg-type]
    )

    assert any("MEASURABLE MEDIA SIGNALS" in prompt for prompt in provider.prompts)
    assert any("audio_peak=0.93" in prompt for prompt in provider.prompts)
    assert result.candidates[0]["media_signals"]["audio_peak"] == 0.93


def test_recorded_candidate_filter_relaxes_duration_at_high_sensitivity() -> None:
    clip = moment_detector_module.LLMClip(start=0.0, end=6.0, title="Quick punchline")
    chunk = TranscriptChunk(
        index=0,
        start=0.0,
        end=10.0,
        segments=[{"start": 0.0, "end": 10.0, "text": "A very short punchline lands."}],
    )
    high = moment_detector_module._filter_candidate(
        clip, chunk, 20.0, 60.0, tuning=tuning_for("high")
    )
    low = moment_detector_module._filter_candidate(
        clip, chunk, 20.0, 60.0, tuning=tuning_for("low")
    )
    assert high is not None
    assert low is None


def test_ranker_applies_media_and_feedback_boosts() -> None:
    segments = [
        {
            "start": 0.0,
            "end": 30.0,
            "text": "That is absolutely wild, everyone starts laughing and applauding at once.",
        }
    ]
    candidate = {
        "start": 0.0,
        "end": 30.0,
        "title": "The reaction",
        "hook": "That is absolutely wild",
        "description": "Everyone reacts at once.",
        "reason": "A complete surprise beat.",
        "category": "insight",
        "llm_scores": {key: 50.0 for key in ("hook", "emotion", "standalone", "value", "story", "pacing")},
        "media_signals": {},
    }
    feedback = FeedbackProfile(
        category_boost={"reaction": 6.0},
        duration_boost={"<= 45": 4.0},
        dimension_bias={"emotion": 5.0},
        score_adjustment=2.0,
    )

    plain = score_candidate(candidate, segments, sensitivity_level="balanced")
    media = score_candidate(
        {
            **candidate,
            "media_signals": {"audio_peak": 0.8, "voice_activity": 0.7, "scene_change": 0.5},
        },
        segments,
        sensitivity_level="balanced",
    )
    learned = score_candidate(
        {**candidate, "category": "reaction"},
        segments,
        sensitivity_level="balanced",
        feedback=feedback,
    )

    assert plain is not None and media is not None and learned is not None
    assert media.composite_score > plain.composite_score
    assert learned.composite_score > plain.composite_score
    assert media.potential in {"high", "medium", "low"}


def test_feedback_profile_learns_from_durable_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        SimpleNamespace(status="APPROVED", category="reaction", duration=40.0, scores_json={"emotion": 80.0}),
        SimpleNamespace(status="APPROVED", category="reaction", duration=42.0, scores_json={"emotion": 78.0}),
        SimpleNamespace(status="APPROVED", category="story", duration=38.0, scores_json={"emotion": 75.0}),
        SimpleNamespace(status="REJECTED", category="insight", duration=20.0, scores_json={"emotion": 40.0}),
    ]

    @contextmanager
    def fake_scope():
        yield SimpleNamespace(
            execute=lambda _query: SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: rows)
            )
        )

    monkeypatch.setattr(feedback_service, "session_scope", fake_scope)
    profile = feedback_service.load_feedback_profile()

    assert profile.approved == 3
    assert profile.rejected == 1
    assert profile.category_boost
    assert profile.duration_adjustment(40.0) != 0.0
    assert profile.dimension_bias.get("emotion", 0.0) > 0.0


def test_media_signal_profile_is_cached_on_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"fake-video")
    calls = {"audio": 0, "visual": 0}

    def fake_audio(self) -> list[dict[str, float]]:
        calls["audio"] += 1
        return [
            {"t": 0.0, "rms": 0.05, "peak": 0.2, "voice": 0.1, "speech": 0.1},
            {"t": 1.0, "rms": 0.4, "peak": 0.8, "voice": 0.6, "speech": 0.5},
        ]

    monkeypatch.setattr(MediaSignalProfile, "_audio_rows", fake_audio)
    monkeypatch.setattr(MediaSignalProfile, "_visual_rows", lambda self: [])

    first = MediaSignalProfile(source_path=source, cache_dir=tmp_path).signals_for(0.5, 1.5)
    second = MediaSignalProfile(source_path=source, cache_dir=tmp_path).signals_for(0.5, 1.5)

    assert calls["audio"] == 1
    assert calls["visual"] == 0
    assert second == first
    assert second["audio_energy"] > 0


def test_media_signal_profile_handles_missing_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "silent.mp4"
    source.write_bytes(b"fake-video")
    monkeypatch.setattr(
        MediaSignalProfile,
        "_visual_rows",
        lambda self: [
            {"t": 0.0, "visual": 0.1, "scene": 0.05},
            {"t": 1.0, "visual": 0.6, "scene": 0.5},
        ],
    )

    profile = MediaSignalProfile(source_path=source, audio_path=None, cache_dir=tmp_path)
    signals = profile.signals_for(0.0, 1.0)

    assert signals["audio_energy"] == 0.0
    assert signals["visual_activity"] > 0.0


def test_live_sampler_caches_finalized_segment_features(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    segment_path = tmp_path / "seg.ts"
    segment_path.write_bytes(b"finalized-segment")
    sampler = LiveSignalSampler(buffer=SimpleNamespace(segments=lambda complete_only=True: []))
    calls = {"audio": 0, "visual": 0}

    def fake_audio(_path: Path):
        calls["audio"] += 1
        return True, (0.1, 0.5, 0.4, 0.3)

    def fake_visual(_path: Path):
        calls["visual"] += 1
        return True, (0.4, 0.3)

    monkeypatch.setattr(LiveSignalSampler, "_extract_audio", staticmethod(fake_audio))
    monkeypatch.setattr(LiveSignalSampler, "_extract_visual", staticmethod(fake_visual))
    segment = Segment(path=segment_path, start=0.0, end=2.0, index=0)

    first = sampler._features_for(segment)
    second = sampler._features_for(segment)

    assert first == second
    assert calls == {"audio": 1, "visual": 1}
    assert first.audio_peak == 0.5


def test_live_sampler_handles_missing_finalized_segments() -> None:
    sampler = LiveSignalSampler(buffer=SimpleNamespace(segments=lambda complete_only=True: []))
    assert sampler.collect() == {}


def test_chat_monitor_emits_from_media_signals_without_chat() -> None:
    stop = threading.Event()
    moments = []

    def on_moment(score) -> None:
        moments.append(score)
        stop.set()

    monitor = LiveChatMonitor(
        "session-1",
        epoch=datetime.now(timezone.utc),
        stop_event=stop,
        on_moment=on_moment,
        sensitivity_level="high",
    )
    monitor.signal_sampler = SimpleNamespace(
        collect=lambda: {"audio_energy": 0.9, "voice_activity": 0.8, "scene_change": 0.7},
        stats=lambda: {},
    )
    monitor._maybe_prune = lambda _now: None  # type: ignore[method-assign]

    monitor._loop()

    assert len(moments) == 1
    score = moments[0]
    assert score.should_emit
    assert score.potential in {"high", "medium"}
    assert score.media_signals
    assert monitor.unique_authors() == 0


def test_sensitivity_schema_fields_are_accepted() -> None:
    assert AnalysisSettings(sensitivity_level="high").sensitivity_level == "high"
    config = LiveConfig(sensitivity_level="high", sensitivity=0.9)
    assert config.sensitivity_level == "high"
    assert config.sensitivity == 0.9
