"""Focused tests for the Auto Edit & Publish integration layer.

External services are not called. These tests cover the boundaries where the
feature can regress: safe defaults, preset mapping, idempotent enqueueing,
public-upload gates, derived statuses and rendering switches.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.models import (
    AutoEditSettingsRow,
    AutoProcessClip,
    AutoProcessRun,
    Clip,
    Project,
    PublishJob,
)
from app.db.session import SessionLocal, init_db
from app.main import app
from app.schemas.auto_edit import AutoEditSettings, AutoEditSettingsUpdate
from app.schemas.auto_process import AutoProcessConfig
from app.services import auto_edit, auto_process
from app.services.subtitle_generator import SubtitleStyle, _alignment_and_pos
from app.services.video_editor import _dead_air_expression, render_clip

pytestmark = pytest.mark.usefixtures("_database")


@pytest.fixture(scope="module", autouse=True)
def _database() -> None:
    init_db()


@pytest.fixture(autouse=True)
def _reset_settings() -> None:
    with SessionLocal() as db:
        row = db.get(AutoEditSettingsRow, "global")
        if row is not None:
            db.delete(row)
        db.commit()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(auto_process, "_advance_run", lambda run_id: None)
    with TestClient(app) as test_client:
        yield test_client


def _project_with_clip(db, tmp_path: Path) -> tuple[Project, Clip]:
    source = tmp_path / f"source-{uuid.uuid4().hex}.mp4"
    source.write_bytes(b"0" * 1024)
    project = Project(title="Auto edit test", source_path=str(source), status="READY")
    db.add(project)
    db.flush()
    clip = Clip(
        project_id=project.id,
        start=0.0,
        end=12.0,
        duration=12.0,
        title="Test clip",
        status="SUGGESTED",
        composite_score=90.0,
        render_settings_json={"aspect_ratio": "16:9"},
    )
    db.add(clip)
    db.commit()
    db.refresh(project)
    db.refresh(clip)
    return project, clip


def test_defaults_are_opt_in_and_public_uploads_confirmation_is_off() -> None:
    with SessionLocal() as db:
        settings = auto_edit.get_settings(db)
    assert settings.auto_edit_enabled is False
    assert settings.auto_upload_enabled is False
    assert settings.allow_public_uploads is False
    assert settings.config.publishing.mode == "save_only"
    assert settings.config.publishing.confirm_public is False


def test_settings_update_round_trip() -> None:
    with SessionLocal() as db:
        updated = auto_edit.save_settings(
            db,
            AutoEditSettingsUpdate(
                auto_edit_enabled=True,
                preset="gaming",
                output_format="16:9",
                upload_destination="regular",
                config=AutoProcessConfig(),
            ),
        )
        assert updated.auto_edit_enabled is True
        assert updated.preset == "gaming"
        assert updated.output_format == "16:9"
        assert updated.config.youtube.destination == "shorts"  # untouched nested field
        saved = auto_edit.get_settings(db)
    assert saved.preset == "gaming"
    assert saved.output_format == "16:9"


def test_presets_map_onto_existing_render_settings(tmp_path: Path) -> None:
    base = AutoProcessConfig()
    gaming = auto_process.apply_editing_preset(base, "gaming")
    assert gaming.render.facecam_enabled is True
    assert gaming.render.facecam_layout == "gameplay_facecam"
    assert gaming.render.zoom is True
    assert gaming.caption.position == "lower_middle"

    with SessionLocal() as db:
        project, clip = _project_with_clip(db, tmp_path)
        payload = auto_process.build_render_settings(clip, gaming)
        db.rollback()
    assert payload["aspect_ratio"] == "16:9"  # preserved from the clip
    assert payload["facecam_layout"] == "gameplay_facecam"
    assert payload["facecam_enabled"] is True
    assert payload["zoom"] is True
    assert payload["caption_position"] == "lower_middle"


def test_automatic_enqueue_is_idempotent_and_uploads_are_gated(tmp_path: Path) -> None:
    with SessionLocal() as db:
        project, clip = _project_with_clip(db, tmp_path)
        auto_edit.save_settings(
            db,
            AutoEditSettingsUpdate(
                auto_edit_enabled=True,
                auto_upload_enabled=True,
                allow_public_uploads=False,
                output_format="9:16",
                config=AutoProcessConfig(),
            ),
        )
        settings = auto_edit.get_settings(db)
        settings.config.youtube.visibility = "public"
        auto_edit.save_settings(db, AutoEditSettingsUpdate(config=settings.config))

        first = auto_edit.enqueue_auto_edit(db, project, [clip.id], trigger="analysis")
        second = auto_edit.enqueue_auto_edit(db, project, [clip.id], trigger="analysis")
        assert first is not None and second is not None
        assert first.id == second.id

        runs = db.query(AutoProcessRun).filter(AutoProcessRun.project_id == project.id).all()
        rows = db.query(AutoProcessClip).filter(AutoProcessClip.clip_id == clip.id).all()
        assert len(runs) == 1
        assert len(rows) == 1

        config = AutoProcessConfig.model_validate(runs[0].config_json or {})
        assert config.render.aspect_ratio == "9:16"
        assert config.youtube.enabled is True
        assert config.instagram.enabled is False
        assert config.publishing.mode == "publish"
        # Public visibility alone must never pre-authorize a public upload.
        assert config.publishing.confirm_public is False


def test_disabled_auto_edit_does_not_enqueue(tmp_path: Path) -> None:
    with SessionLocal() as db:
        project, clip = _project_with_clip(db, tmp_path)
        auto_edit.enqueue_from_worker(db, project.id, [clip.id], "analysis")
        assert db.query(AutoProcessRun).filter(AutoProcessRun.project_id == project.id).count() == 0


def test_resolve_config_requires_explicit_public_authorization() -> None:
    unsafe = AutoEditSettings(auto_upload_enabled=True, allow_public_uploads=True)
    unsafe.config.youtube.visibility = "public"
    config = auto_edit.resolve_config(unsafe, auto_enqueue=True)
    assert config.publishing.confirm_public is True

    safe = AutoEditSettings(auto_upload_enabled=True, allow_public_uploads=False)
    safe.config.youtube.visibility = "public"
    assert auto_edit.resolve_config(safe, auto_enqueue=True).publishing.confirm_public is False


def test_derived_status_reflects_publish_and_render_state(tmp_path: Path) -> None:
    with SessionLocal() as db:
        project, clip = _project_with_clip(db, tmp_path)
        run = AutoProcessRun(project_id=project.id, status="PROCESSING", config_json={"editing_preset": "podcast"})
        db.add(run)
        db.flush()
        row = AutoProcessClip(
            run_id=run.id,
            clip_id=clip.id,
            status="PUBLISHING",
            stage="PUBLISHING",
            youtube_status="RUNNING",
        )
        db.add(row)
        db.flush()
        status = auto_edit.clip_edit_status(db, clip.id)
        assert status["editing_status"] == "Uploading"
        assert status["editing_preset"] == "podcast"

        job = PublishJob(
            clip_id=clip.id,
            platform="youtube",
            status="PUBLISHED",
            remote_url="https://youtu.be/example",
            idempotency_key=f"{clip.id}:youtube:{uuid.uuid4().hex}",
            render_fingerprint=uuid.uuid4().hex,
        )
        db.add(job)
        db.flush()
        status = auto_edit.clip_edit_status(db, clip.id)
        assert status["editing_status"] == "Published"
        assert status["publish_url"] == "https://youtu.be/example"


def test_lower_middle_caption_position_uses_safe_area() -> None:
    style = SubtitleStyle.from_settings(
        {"caption_position": "lower_middle", "custom_caption_style": True}
    )
    alignment, _x, y = _alignment_and_pos(style, 1080, 1920)
    assert alignment == 5
    assert 1100 < y < 1300


def test_dead_air_expression_only_marks_detected_gaps() -> None:
    assert _dead_air_expression([]) is None
    expression = _dead_air_expression([(1.2, 3.4)])
    assert expression == "between(t,1.200,3.400)"
    # Both filter chains wrap the shared expression in not(...).
    assert f"not({expression})" == "not(between(t,1.200,3.400))"


def test_settings_api_defaults_and_partial_update(client) -> None:
    response = client.get("/api/settings/auto-edit")
    assert response.status_code == 200
    payload = response.json()
    assert payload["auto_edit_enabled"] is False
    assert payload["auto_upload_enabled"] is False
    assert payload["allow_public_uploads"] is False
    assert payload["preset"] == "viral_shorts"
    assert payload["output_format"] == "9:16"
    assert payload["youtube_connected"] is False

    updated = client.put(
        "/api/settings/auto-edit",
        json={"auto_edit_enabled": True, "preset": "gaming", "output_format": "16:9"},
    )
    assert updated.status_code == 200
    assert updated.json()["auto_edit_enabled"] is True
    assert updated.json()["preset"] == "gaming"
    assert updated.json()["output_format"] == "16:9"

    fetched = client.get("/api/settings/auto-edit").json()
    assert fetched["preset"] == "gaming"
    assert fetched["config"]["youtube"]["visibility"] == "private"
    assert fetched["updated_at"] is not None


def test_manual_auto_edit_endpoint_uses_saved_defaults_and_blocks_public(client, tmp_path) -> None:
    with SessionLocal() as db:
        _project, clip = _project_with_clip(db, tmp_path)
        clip_id = clip.id

    saved = client.get("/api/settings/auto-edit").json()
    saved["config"]["youtube"]["visibility"] = "public"
    saved["config"]["publishing"]["mode"] = "publish"
    # A legacy config must not be able to smuggle public authorization in.
    saved["config"]["publishing"]["confirm_public"] = True
    response = client.put(
        "/api/settings/auto-edit",
        json={
            "auto_edit_enabled": False,
            "auto_upload_enabled": True,
            "allow_public_uploads": False,
            "preset": "podcast",
            "output_format": "16:9",
            "upload_destination": "regular",
            "config": saved["config"],
        },
    )
    assert response.status_code == 200

    queued = client.post(f"/api/clips/{clip_id}/auto-edit")
    assert queued.status_code == 202
    run = queued.json()
    assert run["clips"][0]["clip_id"] == clip_id
    assert run["config"]["editing_preset"] == "podcast"
    assert run["config"]["render"]["aspect_ratio"] == "16:9"
    assert run["config"]["youtube"]["destination"] == "regular"
    assert run["config"]["publishing"]["mode"] == "publish"
    # Visibility + legacy confirm_public are not enough without the global opt-in.
    assert run["config"]["publishing"]["confirm_public"] is False

    with SessionLocal() as db:
        rows = db.query(AutoProcessRun).filter(AutoProcessRun.project_id == _project.id).all()
        assert len(rows) == 1
        assert rows[0].config_json["editing_preset"] == "podcast"


def test_manual_auto_edit_endpoint_honours_explicit_config(client, tmp_path) -> None:
    with SessionLocal() as db:
        _project, clip = _project_with_clip(db, tmp_path)
        clip_id = clip.id

    queued = client.post(
        f"/api/clips/{clip_id}/auto-edit",
        json={"config": {"caption": {"enabled": False}, "publishing": {"mode": "save_only"}}},
    )
    assert queued.status_code == 202
    run = queued.json()
    assert run["clips"][0]["clip_id"] == clip_id
    assert run["config"]["caption"]["enabled"] is False
    assert run["config"]["publishing"]["mode"] == "save_only"


def test_public_authorization_requires_global_opt_in(client) -> None:
    saved = client.get("/api/settings/auto-edit").json()
    saved["config"]["youtube"]["visibility"] = "public"
    response = client.put(
        "/api/settings/auto-edit",
        json={"allow_public_uploads": True, "config": saved["config"]},
    )
    assert response.status_code == 200
    with SessionLocal() as db:
        allowed = auto_edit.resolve_config(auto_edit.get_settings(db), auto_enqueue=True)
    assert allowed.publishing.confirm_public is True


def test_derived_status_reports_failed_render_and_publish_error(tmp_path: Path) -> None:
    with SessionLocal() as db:
        project, clip = _project_with_clip(db, tmp_path)
        run = AutoProcessRun(project_id=project.id, status="FAILED", config_json={"editing_preset": "minimal"})
        db.add(run)
        db.flush()
        row = AutoProcessClip(
            run_id=run.id,
            clip_id=clip.id,
            status="FAILED",
            stage="RENDERING",
            render_status="FAILED",
            error="Render failed",
        )
        db.add(row)
        db.flush()
        status = auto_edit.clip_edit_status(db, clip.id)
        assert status["editing_status"] == "Failed"
        assert status["publish_error"] == "Render failed"

        job = PublishJob(
            clip_id=clip.id,
            platform="youtube",
            status="FAILED",
            error="Quota exceeded",
            idempotency_key=f"{clip.id}:youtube:{uuid.uuid4().hex}",
            render_fingerprint=uuid.uuid4().hex,
        )
        db.add(job)
        db.flush()
        status = auto_edit.clip_edit_status(db, clip.id)
        assert status["editing_status"] == "Failed"
        assert status["publish_error"] == "Quota exceeded"


def _ffmpeg_available() -> bool:
    return bool(shutil.which(settings.ffmpeg_binary) and shutil.which(settings.ffprobe_binary))


def _make_video_with_silence(path: Path) -> None:
    result = subprocess.run(
        [
            settings.ffmpeg_binary,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000:duration=2",
            "-f",
            "lavfi",
            "-t",
            "2",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:sample_rate=48000:duration=2",
            "-filter_complex",
            "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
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


@pytest.mark.skipif(not _ffmpeg_available(), reason="FFmpeg/FFprobe are required")
def test_render_verifies_intentionally_shortened_dead_air_output(tmp_path: Path) -> None:
    source = tmp_path / "source-with-silence.mp4"
    _make_video_with_silence(source)
    segments = [
        {
            "start": float(index),
            "end": float(index + 1),
            "text": "This moment shows the story.",
            "words": [
                {
                    "start": float(index),
                    "end": float(index + 0.9),
                    "word": "This moment shows the story.",
                    "probability": 0.99,
                }
            ],
        }
        for index in range(6)
    ]
    result = render_clip(
        source_path=source,
        output_path=tmp_path / "trimmed.mp4",
        thumbnail_path=tmp_path / "trimmed.jpg",
        start=0.0,
        end=6.0,
        segments=segments,
        source_width=640,
        source_height=360,
        has_audio=True,
        render_settings={
            "aspect_ratio": "9:16",
            "remove_dead_air": True,
            "dead_air_threshold_sec": 0.85,
            "normalize_audio": False,
            "reframe_mode": "center",
        },
    )
    assert result.output_path.exists()
    assert (result.width, result.height) == (1080, 1920)
    # The 2-second silent gap is cut, but verification must accept the shorter
    # output instead of treating it as a failed render.
    assert result.duration < 5.2
    assert any("silent gap" in warning for warning in result.warnings)
