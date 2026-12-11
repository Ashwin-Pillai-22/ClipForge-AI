"""End-to-end pipeline test with a synthetic video and a stub LLM.

This exercises the real orchestration, transcript persistence, ranking and
FFmpeg render/verification path without downloading whisper weights or calling a
local model. The full live pipeline is exercised separately by the manual E2E
script in scripts/e2e_smoke.py.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from app.config import settings
from app.db.models import Clip, Job, Project, Transcript
from app.db.session import init_db, session_scope
from app.services.llm.base import LLMResponse
from app.services.transcriber import TranscriptionResult
from app.workers import processing_worker


pytestmark = pytest.mark.integration


def _ffmpeg_available() -> bool:
    return shutil.which(settings.ffmpeg_binary) is not None and shutil.which(settings.ffprobe_binary) is not None


def _make_video(path: Path, seconds: int = 8) -> None:
    result = subprocess.run(
        [
            settings.ffmpeg_binary,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=640x360:rate=30:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=220:sample_rate=48000:duration={seconds}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def _fake_transcript(seconds: int = 8) -> TranscriptionResult:
    segments = []
    words = []
    vocabulary = ["this", "moment", "shows", "the", "whole", "story", "clearly", "today"]
    for index in range(seconds):
        segment_words = []
        for offset in range(4):
            start = index + offset * 0.25
            word = {
                "start": round(start, 3),
                "end": round(start + 0.22, 3),
                "word": vocabulary[(index + offset) % len(vocabulary)],
                "probability": 0.95,
            }
            segment_words.append(word)
            words.append(word)
        segments.append(
            {
                "id": index,
                "start": float(index),
                "end": float(index + 1),
                "text": " ".join(word["word"] for word in segment_words) + ".",
                "speaker": None,
                "words": segment_words,
            }
        )
    return TranscriptionResult(
        language="en",
        language_probability=0.99,
        duration=float(seconds),
        segments=segments,
        words=words,
        model="test-stub",
        device="cpu",
        compute_type="int8",
    )


class _StubProvider:
    name = "stub"
    model = "stub-model"

    def health(self) -> tuple[bool, str]:
        return True, "stub provider ready"

    def complete_json(self, system_prompt: str, user_prompt: str, **_: object) -> LLMResponse:
        payload = {
            "clips": [
                {
                    "start": 0.0,
                    "end": 7.5,
                    "title": "The whole story in one moment",
                    "hook": "Here is the moment that matters",
                    "description": "A self-contained explanation with a clear payoff.",
                    "category": "story",
                    "reason": "Complete arc and strong opening line.",
                    "opening_line": "This moment shows the whole story.",
                    "closing_line": "That is the point.",
                    "scores": {
                        "hook": 88,
                        "emotion": 72,
                        "standalone": 90,
                        "value": 80,
                        "story": 92,
                        "pacing": 76,
                    },
                }
            ]
        }
        return LLMResponse(text=json.dumps(payload), provider=self.name, model=self.model, latency_ms=1)


@pytest.mark.skipif(not _ffmpeg_available(), reason="FFmpeg/FFprobe are required")
def test_analyze_and_render_pipeline(tmp_path, monkeypatch):
    init_db()
    video_path = tmp_path / "source.mp4"
    _make_video(video_path, seconds=8)

    transcript = _fake_transcript(8)
    monkeypatch.setattr(processing_worker, "transcribe", lambda *args, **kwargs: transcript)
    monkeypatch.setattr(processing_worker, "get_provider", lambda: _StubProvider())

    with session_scope() as db:
        project = Project(
            title="Integration test",
            source_type="upload",
            source_path=str(video_path),
            original_filename="source.mp4",
            status="UPLOADED",
            settings_json={"target_min_sec": 4, "target_max_sec": 8, "max_clips": 2, "language": "en"},
        )
        db.add(project)
        db.flush()
        job = Job(project_id=project.id, kind="analyze", status="ANALYZING", payload_json={})
        db.add(job)
        db.flush()
        project_id = project.id
        analyze_job_id = job.id

    processing_worker._run_analyze(analyze_job_id, processing_worker._Context(analyze_job_id, threading.Event()))

    with session_scope() as db:
        analyze_job = db.get(Job, analyze_job_id)
        assert analyze_job is not None and analyze_job.status == "COMPLETED"
        stored = db.execute(Transcript.__table__.select().where(Transcript.project_id == project_id)).first()
        assert stored is not None
        clips = db.execute(Clip.__table__.select().where(Clip.project_id == project_id)).fetchall()
        assert len(clips) == 1
        clip_id = clips[0].id
        assert clips[0].composite_score > 0
        assert clips[0].scores_json["hook"] > 0
        project_row = db.get(Project, project_id)
        assert project_row is not None and project_row.status == "READY"
        render_job = Job(
            project_id=project_id,
            kind="render",
            status="RENDERING",
            payload_json={
                "clip_ids": [clip_id],
                "render_settings": {
                    "reframe_mode": "center",
                    "caption_preset": "minimal",
                    "normalize_audio": True,
                },
            },
        )
        db.add(render_job)
        db.flush()
        render_job_id = render_job.id

    processing_worker._run_render(render_job_id, processing_worker._Context(render_job_id, threading.Event()))

    with session_scope() as db:
        clip = db.get(Clip, clip_id)
        assert clip is not None
        assert clip.status == "COMPLETED", clip.render_error
        assert clip.output_path and Path(clip.output_path).exists()
        assert Path(clip.output_path).stat().st_size > 10_000
        assert (clip.out_width, clip.out_height) == (1080, 1920)
        assert clip.thumbnail_path and Path(clip.thumbnail_path).exists()
        assert (Path(clip.output_path).parent / "captions.ass").exists()
        render_job = db.get(Job, render_job_id)
        assert render_job is not None and render_job.status == "COMPLETED"

        probe = subprocess.run(
            [
                settings.ffprobe_binary,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                clip.output_path,
            ],
            capture_output=True,
            text=True,
        )
        assert probe.returncode == 0
        streams = json.loads(probe.stdout)["streams"]
        video = next(stream for stream in streams if stream["codec_type"] == "video")
        audio = next(stream for stream in streams if stream["codec_type"] == "audio")
        assert (video["width"], video["height"]) == (1080, 1920)
        assert video["codec_name"] == "h264"
        assert audio["codec_name"] == "aac"
