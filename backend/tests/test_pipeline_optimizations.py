"""Latency optimization regressions for the live clip pipeline."""

from __future__ import annotations

import os
import queue
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import settings
from app.core.exceptions import TranscriptionError
from app.db.models import (
    Clip,
    Job,
    LiveClip,
    LiveStreamSession,
    Project,
    ViralMomentDetection,
    utcnow,
)
from app.db.session import init_db, session_scope
from app.services import transcriber
from app.services.live import manager as manager_module
from app.services.transcriber import (
    TranscriptionResult,
    cache_transcript,
    load_cached_transcript,
)
from app.services.video_analyzer import MediaInfo
from app.workers import processing_worker as pw
from app.workers.queue import LocalJobQueue


def _result() -> TranscriptionResult:
    return TranscriptionResult(
        language="en",
        language_probability=0.99,
        duration=12.0,
        segments=[
            {
                "id": 0,
                "start": 0.0,
                "end": 12.0,
                "text": "that was insane",
                "speaker": None,
                "words": [{"start": 0.0, "end": 0.4, "word": "insane", "probability": 0.9}],
            }
        ],
        words=[{"start": 0.0, "end": 0.4, "word": "insane", "probability": 0.9}],
        model=settings.whisper_model,
        device="cpu",
        compute_type="int8",
    )


def _session() -> str:
    init_db()
    session_id = f"lvs_{uuid.uuid4().hex[:20]}"
    with session_scope() as db:
        db.add(
            LiveStreamSession(
                id=session_id,
                url="https://example.com/live",
                platform="youtube",
                title="Latency test",
                stream_title="Latency test",
                status="CONNECTED",
                chat_status="UNAVAILABLE",
                config_json={},
                stats_json={},
            )
        )
    return session_id


def test_transcript_cache_requires_matching_media_and_language(tmp_path: Path) -> None:
    media = tmp_path / "audio.wav"
    media.write_bytes(b"wav-bytes")

    cache_transcript(_result(), media, language="en")
    cached = load_cached_transcript(media, language="en")
    assert cached is not None
    assert cached.segments[0]["text"] == "that was insane"
    assert load_cached_transcript(media, language="es") is None

    original_ns = media.stat().st_mtime_ns
    os.utime(media, ns=(original_ns + 1_000_000, original_ns + 1_000_000))
    assert load_cached_transcript(media, language="en") is None


def test_cuda_marker_short_circuits_future_jobs(monkeypatch, tmp_path: Path) -> None:
    marker = tmp_path / "cuda-unavailable.json"
    monkeypatch.setattr(transcriber, "_cuda_marker_path", lambda: marker)
    monkeypatch.setattr(transcriber, "_CUDA_UNAVAILABLE", False)

    transcriber.mark_cuda_unavailable()

    assert marker.exists()
    assert transcriber.is_cuda_unavailable()
    assert transcriber.resolve_device("auto") == ("cpu", "int8")
    with pytest.raises(TranscriptionError):
        transcriber.resolve_device("cuda")


def test_cuda_fallback_is_persisted(monkeypatch, tmp_path: Path) -> None:
    marker = tmp_path / "cuda-unavailable.json"
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"wav")
    monkeypatch.setattr(transcriber, "_cuda_marker_path", lambda: marker)
    monkeypatch.setattr(transcriber, "_CUDA_UNAVAILABLE", False)
    monkeypatch.setattr(settings, "whisper_device", "auto")
    load_calls: list[str] = []

    def load_sequence(*_args, **kwargs):
        device = kwargs.get("device_override")
        load_calls.append(device or "auto")
        if device == "cpu":
            return object(), "cpu", "int8"
        return object(), "cuda", "float16"

    decode_calls = {"count": 0}
    decoded = (
        [{"id": 0, "start": 0.0, "end": 1.0, "text": "hi", "words": []}],
        [],
        SimpleNamespace(duration=1.0, language="en", language_probability=0.9),
        1.0,
    )

    def decode_sequence(*_args, **_kwargs):
        decode_calls["count"] += 1
        if decode_calls["count"] == 1:
            raise TranscriptionError("cublas64_12.dll could not be loaded")
        return decoded

    monkeypatch.setattr(transcriber, "load_model", load_sequence)
    monkeypatch.setattr(transcriber, "_run_transcription", decode_sequence)
    transcriber.transcribe(audio, duration_hint=1.0)

    assert load_calls == ["auto", "cpu"]
    assert decode_calls["count"] == 2
    assert marker.exists()


def test_global_queue_prioritizes_live_and_render_jobs() -> None:
    init_db()
    project_id = f"prj_{uuid.uuid4().hex[:12]}"
    now = utcnow()
    with session_scope() as db:
        db.add(
            Project(
                id=project_id,
                title="Queue test",
                source_type="upload",
                source_path="source.mp4",
                status="QUEUED",
                settings_json={},
            )
        )
        for suffix, kind, priority, created in (
            ("analyze", "analyze", 0.0, now - timedelta(minutes=5)),
            ("render", "render", 80.0, now - timedelta(minutes=4)),
            ("live", "live_clip", 0.0, now - timedelta(minutes=3)),
        ):
            db.add(
                Job(
                    id=f"job_{suffix}_{uuid.uuid4().hex[:8]}",
                    project_id=project_id,
                    kind=kind,
                    status="QUEUED",
                    stage="QUEUED",
                    payload_json={"priority": priority},
                    created_at=created,
                )
            )

    worker = LocalJobQueue(lambda *_args: None)
    assert worker._claim().startswith("job_live_")
    assert worker._claim().startswith("job_render_")
    assert worker._claim().startswith("job_analyze_")
    assert worker._claim() is None


def test_moment_queue_backpressure_keeps_higher_scores() -> None:
    session_id = _session()
    with session_scope() as db:
        moments = []
        for score in (10.0, 95.0, 55.0):
            moment = ViralMomentDetection(
                session_id=session_id,
                at=10.0,
                window_start=0.0,
                window_end=10.0,
                score=score,
                signals_json={},
                status="DETECTED",
            )
            db.add(moment)
            moments.append(moment)
        db.flush()
        ids = [moment.id for moment in moments]

    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="youtube",
        url="https://example.com/live",
        epoch=utcnow(),
        config={"pre_event_sec": 5.0},
    )
    runtime.clip_queue = queue.Queue(maxsize=2)

    for moment_id in ids:
        manager_module.manager._enqueue_moment(runtime, moment_id)

    queued = []
    while not runtime.clip_queue.empty():
        queued.append(runtime.clip_queue.get_nowait())
    assert set(queued) == {ids[1], ids[2]}
    assert runtime.dropped_moments == 1
    with session_scope() as db:
        assert db.get(ViralMomentDetection, ids[0]).status == "SKIPPED"


def test_live_preparation_reuses_capture_assets_and_transcript_cache(monkeypatch, tmp_path: Path) -> None:
    init_db()
    session_id = _session()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"mp4")
    thumbnail = tmp_path / "thumb.jpg"
    thumbnail.write_bytes(b"jpg")
    project_id = f"prj_{uuid.uuid4().hex[:12]}"
    clip_id = f"clip_{uuid.uuid4().hex[:12]}"
    live_clip_id = f"lvc_{uuid.uuid4().hex[:12]}"
    detected_at = (utcnow() - timedelta(seconds=12)).isoformat()
    captured_at = (utcnow() - timedelta(seconds=8)).isoformat()

    media_info = MediaInfo(
        duration=12.0,
        width=1080,
        height=1920,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac",
        audio_channels=1,
        sample_rate=16000,
        has_audio=True,
        size_bytes=len(source.read_bytes()),
    ).to_dict()

    with session_scope() as db:
        db.add(
            Project(
                id=project_id,
                title="Latency live clip",
                source_type="live",
                source_path=str(source),
                status="QUEUED",
                settings_json={},
            )
        )
        db.add(
            Clip(
                id=clip_id,
                project_id=project_id,
                start=0.0,
                end=12.0,
                duration=12.0,
                title="Latency clip",
                status="APPROVED",
            )
        )
        db.add(
            LiveClip(
                id=live_clip_id,
                session_id=session_id,
                project_id=project_id,
                clip_id=clip_id,
                title="Latency clip",
                platform="youtube",
                stream_title="Latency test",
                source_url="https://example.com/live",
                mode="auto",
                duration=12.0,
                status="PROCESSING",
                processing_status="QUEUED",
                file_path=str(source),
                thumbnail_path=str(thumbnail),
                signals_json={},
            )
        )

    monkeypatch.setattr(pw, "check_disk_space", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pw,
        "probe_media",
        lambda *_args, **_kwargs: pytest.fail("probe_media should be reused from the job payload"),
    )
    monkeypatch.setattr(
        pw,
        "generate_source_thumbnail",
        lambda *_args, **_kwargs: pytest.fail("thumbnail should be reused from capture"),
    )
    monkeypatch.setattr(pw, "unload_model", lambda: None)

    def fake_extract(_video, output, **_kwargs):
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"wav")
        return path

    calls = {"transcribe": 0}

    def fake_transcribe(*_args, **_kwargs):
        calls["transcribe"] += 1
        return _result()

    monkeypatch.setattr(pw, "extract_audio", fake_extract)
    monkeypatch.setattr(pw, "transcribe", fake_transcribe)

    for _ in range(2):
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        with session_scope() as db:
            db.add(
                Job(
                    id=job_id,
                    project_id=project_id,
                    kind="live_clip",
                    status="QUEUED",
                    stage="QUEUED",
                    payload_json={
                        "live_clip_id": live_clip_id,
                        "detected_at": detected_at,
                        "captured_at": captured_at,
                        "media_info": media_info,
                        "thumbnail_path": str(thumbnail),
                    },
                )
            )
        pw._run_live_clip(job_id, pw._Context(job_id, threading.Event()))

    assert calls["transcribe"] == 1
    with session_scope() as db:
        live_clip = db.get(LiveClip, live_clip_id)
        assert live_clip is not None
        assert live_clip.status == "READY"
        assert live_clip.signals_json["transcript_cache"] == "hit"
        latency = live_clip.signals_json["latency_ms"]
        assert latency["probe_ms"] == 0
        assert latency["thumbnail_ms"] == 0
        assert latency["transcription_ms"] >= 0
        assert latency["moment_to_ready_ms"] >= 0


def test_render_reuses_verified_output_for_unchanged_source(monkeypatch, tmp_path: Path) -> None:
    init_db()
    _session()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"mp4")
    project_id = f"prj_{uuid.uuid4().hex[:12]}"
    clip_id = f"clip_{uuid.uuid4().hex[:12]}"
    output_dir = settings.clips_dir / clip_id
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "clip.mp4"
    output.write_bytes(b"rendered")
    settings_dict: dict[str, object] = {}
    fingerprint = pw._source_fingerprint(source)

    with session_scope() as db:
        db.add(
            Project(
                id=project_id,
                title="Render reuse",
                source_type="live",
                source_path=str(source),
                status="READY",
                width=1080,
                height=1920,
                fps=30.0,
                has_audio=True,
                settings_json={},
            )
        )
        db.add(
            Clip(
                id=clip_id,
                project_id=project_id,
                start=0.0,
                end=10.0,
                duration=10.0,
                title="Reused render",
                status="COMPLETED",
                output_path=str(output),
                render_settings_json=dict(settings_dict),
                scores_json={
                    "render_source_fingerprint": fingerprint,
                    "render_settings_fingerprint": settings_dict,
                },
            )
        )

    monkeypatch.setattr(pw, "check_disk_space", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pw,
        "render_clip",
        lambda *_args, **_kwargs: pytest.fail("render_clip should be skipped for a current output"),
    )
    monkeypatch.setattr(
        pw,
        "get_metadata_service",
        lambda: SimpleNamespace(start_for_clip=lambda _clip_id: "skipped"),
    )

    job_id = f"job_{uuid.uuid4().hex[:12]}"
    with session_scope() as db:
        db.add(
            Job(
                id=job_id,
                project_id=project_id,
                kind="render",
                status="QUEUED",
                stage="QUEUED",
                payload_json={"clip_ids": [clip_id], "render_settings": settings_dict},
            )
        )
    pw._run_render(job_id, pw._Context(job_id, threading.Event()))

    with session_scope() as db:
        assert db.get(Clip, clip_id).status == "COMPLETED"
