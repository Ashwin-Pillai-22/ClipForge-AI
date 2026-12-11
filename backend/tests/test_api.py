"""HTTP API contract tests (no AI models required)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_health_reports_database_and_worker(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"]["ok"] is True
    assert payload["worker"]["running"] is True


def test_capabilities_include_limits_and_presets(client):
    response = client.get("/api/system/capabilities")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ffmpeg"]["available"] is True
    assert payload["limits"]["max_upload_mb"] > 0
    preset_ids = {preset["id"] for preset in payload["caption_presets"]}
    assert {"modern_podcast", "minimal", "bold_viral", "cinematic"} <= preset_ids
    assert payload["fonts"]


def test_project_crud_and_stats(client):
    created = client.post(
        "/api/projects",
        json={
            "title": "API test project",
            "source_type": "upload",
            "settings": {"target_min_sec": 15, "target_max_sec": 30, "max_clips": 3},
        },
    )
    assert created.status_code == 201
    project = created.json()
    project_id = project["id"]
    assert project["status"] == "DRAFT"
    assert project["settings_json"]["target_min_sec"] == 15

    updated = client.patch(f"/api/projects/{project_id}", json={"title": "Renamed project"})
    assert updated.status_code == 200
    assert updated.json()["title"] == "Renamed project"

    listing = client.get("/api/projects", params={"search": "Renamed"})
    assert listing.status_code == 200
    assert listing.json()["total"] >= 1

    stats = client.get("/api/stats")
    assert stats.status_code == 200
    assert stats.json()["projects"] >= 1

    deleted = client.delete(f"/api/projects/{project_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/projects/{project_id}").status_code == 404


def test_upload_rejects_unsupported_extension(client):
    project_id = client.post("/api/projects", json={"title": "Bad upload"}).json()["id"]
    response = client.post(
        f"/api/projects/{project_id}/upload",
        files={"file": ("notes.txt", b"not a video", "text/plain")},
    )
    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "UNSUPPORTED_FORMAT"
    assert payload["error"]["hint"]
    client.delete(f"/api/projects/{project_id}")


def test_analyze_requires_an_uploaded_source(client):
    project_id = client.post("/api/projects", json={"title": "No source"}).json()["id"]
    response = client.post(f"/api/projects/{project_id}/analyze")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SOURCE_NOT_UPLOADED"
    client.delete(f"/api/projects/{project_id}")


def test_missing_transcript_has_actionable_error(client):
    project_id = client.post("/api/projects", json={"title": "No transcript"}).json()["id"]
    response = client.get(f"/api/projects/{project_id}/transcript")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRANSCRIPT_NOT_FOUND"
    assert "analysis" in response.json()["error"]["hint"].lower()
    client.delete(f"/api/projects/{project_id}")


def test_validation_errors_use_the_error_envelope(client):
    response = client.post("/api/projects", json={"title": ""})
    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "REQUEST_VALIDATION_ERROR"
    assert isinstance(payload["error"]["detail"], list)


def test_unknown_project_returns_404_envelope(client):
    response = client.get("/api/projects/prj_missing")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "PROJECT_NOT_FOUND"


def test_job_pause_resume_and_cancel(client):
    from app.db.models import Job, Project
    from app.db.session import session_scope

    with session_scope() as db:
        project = Project(title="Pause test", source_type="upload", status="ANALYZING")
        db.add(project)
        db.flush()
        job = Job(
            project_id=project.id,
            kind="live_clip",
            status="ANALYZING",
            stage="TRANSCRIBING",
            progress=20.0,
            message="Transcribing live clip",
        )
        db.add(job)
        db.commit()
        job_id = job.id
        project_id = project.id

    try:
        paused = client.post(f"/api/jobs/{job_id}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "PAUSED"
        assert client.get(f"/api/jobs/{job_id}").json()["status"] == "PAUSED"

        resumed = client.post(f"/api/jobs/{job_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "ANALYZING"
        assert resumed.json()["stage"] == "TRANSCRIBING"

        assert client.post(f"/api/jobs/{job_id}/pause").status_code == 200
        cancelled = client.post(f"/api/jobs/{job_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["cancel_requested"] is True
    finally:
        with session_scope() as db:
            db.execute(Job.__table__.delete().where(Job.id == job_id))
            db.execute(Project.__table__.delete().where(Project.id == project_id))
