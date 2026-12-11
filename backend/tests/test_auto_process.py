"""Auto process & publish stage-machine tests.

No FFmpeg render, no provider upload and no LLM call happens here. The tests
drive the durable state machine directly and replace the external services at
the boundary, which is exactly where the orchestration risk lives.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.db.models import AutoProcessClip, AutoProcessRun, Clip, Job, Project, PublishJob, utcnow
from app.db.session import SessionLocal, init_db
from app.schemas.auto_process import AutoProcessConfig, PublishClipRequest
from app.schemas.metadata import UploadMetadata
from app.services import auto_process
from app.services.publishing import media as publish_media
from app.services.video_editor import resolve_output_size


@pytest.fixture(scope="module", autouse=True)
def _database():
    init_db()


def _project(db, *, clips: int = 1) -> tuple[Project, list[Clip]]:
    project = Project(title=f"Auto test {uuid.uuid4().hex[:6]}")
    db.add(project)
    db.flush()
    created: list[Clip] = []
    for index in range(clips):
        clip = Clip(
            project_id=project.id,
            start=float(index * 30),
            end=float(index * 30 + 25),
            duration=25.0,
            title=f"Clip {index + 1}",
            transcript=f"Transcript for clip {index + 1} about useful things.",
            description=f"Description {index + 1}",
            category="insight",
            composite_score=90.0 - index,
            status="SUGGESTED",
            render_settings_json={"aspect_ratio": "1:1", "caption_preset": "minimal"},
        )
        db.add(clip)
        created.append(clip)
    db.flush()
    return project, created


def _run_with_rows(db, project: Project, config: AutoProcessConfig, clips: list[Clip]) -> AutoProcessRun:
    run = AutoProcessRun(
        project_id=project.id,
        status="PROCESSING",
        stage="PROCESSING",
        config_json=config.model_dump(mode="json"),
        total_clips=len(clips),
    )
    db.add(run)
    db.flush()
    for index, clip in enumerate(clips):
        db.add(
            AutoProcessClip(
                run_id=run.id,
                clip_id=clip.id,
                position=index,
                status="PENDING",
                stage="PENDING",
                render_settings_json=auto_process.build_render_settings(clip, config),
                caption_status="PENDING",
                render_status="PENDING",
                metadata_status="PENDING",
                youtube_status="PENDING" if config.youtube.enabled else "DISABLED",
                instagram_status="PENDING" if config.instagram.enabled else "DISABLED",
            )
        )
    db.commit()
    db.refresh(run)
    return run


def _mark_rendered(db, clip: Clip, tmp_path: Path) -> None:
    output = tmp_path / f"{clip.id}.mp4"
    output.write_bytes(b"0" * 12_000)
    clip.status = "COMPLETED"
    clip.output_path = str(output)
    clip.thumbnail_path = None
    clip.file_size = output.stat().st_size
    clip.out_width = 1080
    clip.out_height = 1080
    clip.render_ms = 1000
    clip.rendered_at = utcnow()
    clip.metadata_status = "COMPLETED"
    clip.upload_metadata_json = UploadMetadata(
        platform="youtube_shorts",
        titles=[f"Title for {clip.title}"],
        selected_title=0,
        description="A useful clip description.",
        tags=["clip", "insight"],
        hashtags=["#clip", "#insight"],
    ).model_dump(mode="json")
    db.flush()


def test_render_settings_preserve_clip_aspect_and_map_caption_animation():
    db = SessionLocal()
    try:
        _, clips = _project(db)
        config = AutoProcessConfig()
        config.render.resolution = "720p"
        config.render.quality = 21
        config.caption.animation = "karaoke"
        config.caption.background = "semi"
        settings_dict = auto_process.build_render_settings(clips[0], config)

        # Aspect chosen while clipping wins over the default 9:16.
        assert settings_dict["aspect_ratio"] == "1:1"
        assert settings_dict["output_resolution"] == "720p"
        assert settings_dict["video_crf"] == 21
        assert settings_dict["caption_mode"] == "sentence"
        assert settings_dict["caption_animation"] == "fade"
        assert settings_dict["caption_background"] == "semi"
        assert settings_dict["custom_caption_style"] is True
        assert settings_dict["mood_mode"] == "off"
    finally:
        db.close()


def test_resolve_output_size_supports_720p_without_changing_aspect():
    assert resolve_output_size("9:16") == (1080, 1920)
    assert resolve_output_size("9:16", "720p") == (720, 1280)
    assert resolve_output_size("16:9", "720p") == (1280, 720)
    assert resolve_output_size("1:1", "720p") == (720, 720)
    # An unknown value falls back to the historical 1080-class canvas.
    assert resolve_output_size("1:1", "unknown") == (1080, 1080)


def test_platform_metadata_uses_ai_content_and_config_overrides():
    db = SessionLocal()
    try:
        _, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()
        config.youtube.title = "My override title"
        config.youtube.tags = ["shorts"]
        config.youtube.keywords = ["howto"]
        config.youtube.visibility = "public"
        config.instagram.caption = "Instagram override caption"
        config.instagram.hashtags = ["#reels"]

        youtube, instagram = auto_process.build_platform_metadata(clip, config)

        assert youtube["title"] == "My override title"
        assert "shorts" in youtube["tags"]
        assert "howto" in youtube["tags"]
        assert youtube["privacy_status"] == "public"
        assert instagram["caption"].startswith("Instagram override caption")
        assert "#reels" in instagram["hashtags"]
    finally:
        db.close()


def test_save_only_completes_without_publishing(monkeypatch, tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        config = AutoProcessConfig()  # save_only is the default
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clips[0], tmp_path)
        row.status = "VALIDATION"
        row.stage = "VALIDATION"
        row.render_status = "COMPLETED"
        db.commit()

        called = {"count": 0}

        def fail_enqueue(*args, **kwargs):
            called["count"] += 1
            raise AssertionError("save-only must never enqueue a publish")

        monkeypatch.setattr(auto_process.publish_service, "enqueue_publish", fail_enqueue)
        auto_process._advance_validation(db, row, clips[0], config)
        db.commit()

        assert row.status == "COMPLETED"
        assert row.youtube_status == "SAVED"
        assert row.instagram_status == "SAVED"
        assert called["count"] == 0
    finally:
        db.close()


def test_public_youtube_requires_explicit_confirmation(monkeypatch):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        config = AutoProcessConfig()
        config.publishing.mode = "publish"
        config.publishing.require_approval = False
        config.publishing.confirm_public = False
        config.youtube.visibility = "public"
        config.instagram.enabled = False
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        row.status = "VALIDATION"
        db.commit()

        monkeypatch.setattr(
            publish_media,
            "check_platform",
            lambda clip, platform: publish_media.MediaCompatibility(platform=platform),
        )
        auto_process._advance_validation(db, row, clips[0], config)
        db.commit()

        assert row.status == "FAILED"
        assert row.youtube_status == "FAILED"
        assert "confirmation" in (row.error or "").lower()
    finally:
        db.close()


def test_approval_gates_publishing_and_prevents_duplicate_enqueue(monkeypatch, tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()
        config.publishing.mode = "publish"
        config.publishing.require_approval = True
        config.instagram.enabled = False
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clip, tmp_path)
        row.status = "VALIDATION"
        row.stage = "VALIDATION"
        row.render_status = "COMPLETED"
        row.metadata_status = "COMPLETED"
        db.commit()

        monkeypatch.setattr(
            publish_media,
            "check_platform",
            lambda clip, platform: publish_media.MediaCompatibility(platform=platform),
        )

        auto_process._advance_validation(db, row, clip, config)
        db.commit()
        assert row.status == "WAITING_APPROVAL"
        assert row.youtube_status == "READY"

        calls = {"count": 0}

        def fake_enqueue(session, clip_arg, request):
            calls["count"] += 1
            job = PublishJob(
                clip_id=clip_arg.id,
                platform=request.platforms[0],
                status="QUEUED",
                stage="QUEUED",
                message="Queued",
                metadata_json=request.youtube.model_dump() if request.youtube else {},
                idempotency_key=f"test:{uuid.uuid4().hex}",
                render_fingerprint="fingerprint",
            )
            session.add(job)
            session.flush()
            return [job]

        monkeypatch.setattr(auto_process.publish_service, "enqueue_publish", fake_enqueue)

        auto_process.approve_clip(db, row.id)
        db.refresh(row)
        assert row.status == "PUBLISHING"

        auto_process._advance_publishing(db, row, clip, config)
        db.commit()
        assert row.youtube_status == "RUNNING"
        first_job_id = row.youtube_job_id
        assert first_job_id
        assert calls["count"] == 1

        # A second tick must reuse the existing publish job, not enqueue again.
        auto_process._advance_publishing(db, row, clip, config)
        db.commit()
        assert calls["count"] == 1
        assert row.youtube_job_id == first_job_id

        job = db.get(PublishJob, first_job_id)
        job.status = "PUBLISHED"
        job.remote_url = "https://example.test/video"
        db.commit()

        auto_process._advance_publishing(db, row, clip, config)
        db.commit()
        assert row.youtube_status == "PUBLISHED"
        assert row.status == "COMPLETED"
        assert row.published_at is not None
    finally:
        db.close()


def test_one_clip_failure_does_not_stop_the_others(monkeypatch):
    db = SessionLocal()
    try:
        project, clips = _project(db, clips=2)
        config = AutoProcessConfig()
        run = _run_with_rows(db, project, config, clips)
        first_clip_id = clips[0].id

        def fake_start(session, run_arg, row, clip, cfg):
            if clip.id == first_clip_id:
                raise RuntimeError("simulated render setup failure")
            row.status = "RENDERING"
            row.stage = "RENDERING"
            row.render_status = "RUNNING"
            row.progress = 5.0

        monkeypatch.setattr(auto_process, "_start_render", fake_start)
        auto_process._advance_run(run.id)

        db.expire_all()
        refreshed = db.get(AutoProcessRun, run.id)
        rows = {row.clip_id: row for row in refreshed.clips}
        assert rows[first_clip_id].status == "FAILED"
        assert "simulated" in (rows[first_clip_id].error or "")
        other = rows[clips[1].id]
        assert other.status == "RENDERING"
        assert refreshed.status == "PROCESSING"
    finally:
        db.close()


def test_run_resumes_after_restart_from_durable_state(tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()  # save-only
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clip, tmp_path)

        job = Job(
            project_id=project.id,
            kind="render",
            status="COMPLETED",
            stage="COMPLETED",
            progress=100.0,
            message="Rendered",
            payload_json={"clip_ids": [clip.id]},
            finished_at=utcnow(),
        )
        db.add(job)
        db.flush()
        row.status = "RENDERING"
        row.stage = "RENDERING"
        row.render_status = "RUNNING"
        row.render_job_id = job.id
        db.commit()

        auto_process._advance_run(run.id)
        # The stage machine advances one stage per tick; a restart resumes from
        # RENDERING and finishes on the following ticks.
        for _ in range(4):
            db.expire_all()
            refreshed = db.get(AutoProcessRun, run.id)
            if refreshed.status in ("COMPLETED", "FAILED", "CANCELLED"):
                break
            auto_process._advance_run(run.id)

        db.expire_all()
        refreshed = db.get(AutoProcessRun, run.id)
        refreshed_row = refreshed.clips[0]
        assert refreshed_row.render_status == "COMPLETED"
        assert refreshed_row.status == "COMPLETED"
        assert refreshed_row.youtube_status == "SAVED"
        assert refreshed.status == "COMPLETED"
    finally:
        db.close()


def test_manual_publish_requires_a_rendered_clip():
    db = SessionLocal()
    try:
        project, clips = _project(db)
        config = AutoProcessConfig()
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]

        with pytest.raises(Exception) as excinfo:
            auto_process.publish_clip(db, row.id, PublishClipRequest(platforms=["youtube"]))
        assert "render" in str(excinfo.value).lower()
    finally:
        db.close()


def test_retry_after_cancel_clears_run_cancel_flag():
    db = SessionLocal()
    try:
        project, clips = _project(db)
        config = AutoProcessConfig()
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]

        auto_process.cancel_run(db, run.id)
        db.refresh(run)
        db.refresh(row)
        assert run.status == "CANCELLED"
        assert run.cancel_requested is True
        assert row.status == "CANCELLED"

        auto_process.retry_clip(db, row.id)
        db.refresh(run)
        db.refresh(row)
        # A retried clip revives the run instead of being cancelled again on
        # the next scheduler tick.
        assert run.status == "PROCESSING"
        assert run.cancel_requested is False
        assert row.cancel_requested is False
        assert row.status == "PENDING"
    finally:
        db.close()


def test_manual_publish_only_queues_selected_platform(monkeypatch, tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()
        config.publishing.mode = "publish"
        config.publishing.require_approval = True
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clip, tmp_path)
        row.status = "VALIDATION"
        row.stage = "VALIDATION"
        row.render_status = "COMPLETED"
        row.metadata_status = "COMPLETED"
        db.commit()

        monkeypatch.setattr(
            publish_media,
            "check_platform",
            lambda clip_arg, platform: publish_media.MediaCompatibility(platform=platform),
        )
        auto_process._advance_validation(db, row, clip, config)
        db.commit()
        assert row.status == "WAITING_APPROVAL"
        assert row.youtube_status == "READY"
        assert row.instagram_status == "READY"

        platforms: list[str] = []

        def fake_enqueue(session, clip_arg, request):
            platforms.append(request.platforms[0])
            job = PublishJob(
                clip_id=clip_arg.id,
                platform=request.platforms[0],
                status="QUEUED",
                stage="QUEUED",
                message="Queued",
                metadata_json=request.youtube.model_dump() if request.youtube else {},
                idempotency_key=f"test:{uuid.uuid4().hex}",
                render_fingerprint="fingerprint",
            )
            session.add(job)
            session.flush()
            return [job]

        monkeypatch.setattr(auto_process.publish_service, "enqueue_publish", fake_enqueue)

        auto_process.publish_clip(db, row.id, PublishClipRequest(platforms=["youtube"]))
        db.refresh(row)
        # The unselected platform is skipped for this pass, not published.
        assert row.instagram_status == "SKIPPED"
        assert row.status == "PUBLISHING"

        auto_process._advance_publishing(db, row, clip, config)
        db.commit()
        assert platforms == ["youtube"]
        assert row.youtube_status == "RUNNING"
        assert row.instagram_status == "SKIPPED"
    finally:
        db.close()


def test_rerender_clears_previous_approval(tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()
        config.publishing.mode = "publish"
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clip, tmp_path)
        row.status = "COMPLETED"
        row.stage = "COMPLETED"
        row.render_status = "COMPLETED"
        row.metadata_status = "COMPLETED"
        row.approved_at = utcnow()
        db.commit()

        auto_process.rerender_clip(db, row.id)
        db.refresh(row)
        assert row.status == "PENDING"
        # A new file needs a fresh approval before it can be uploaded.
        assert row.approved_at is None
    finally:
        db.close()


def test_retry_after_metadata_failure_skips_render(tmp_path):
    db = SessionLocal()
    try:
        project, clips = _project(db)
        clip = clips[0]
        config = AutoProcessConfig()
        run = _run_with_rows(db, project, config, clips)
        row = run.clips[0]
        _mark_rendered(db, clip, tmp_path)
        row.status = "FAILED"
        row.stage = "FAILED"
        row.render_status = "COMPLETED"
        row.metadata_status = "FAILED"
        clip.metadata_status = "FAILED"
        clip.metadata_error = "simulated metadata failure"
        db.commit()

        auto_process.retry_clip(db, row.id)
        db.refresh(row)
        db.refresh(clip)
        # The render is reused; only metadata is generated again.
        assert row.status == "METADATA"
        assert row.render_status == "COMPLETED"
        assert clip.metadata_status == "NONE"
        assert clip.metadata_error is None
    finally:
        db.close()
