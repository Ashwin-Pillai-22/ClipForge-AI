"""HTTP contract tests for the auto process & publish endpoints.

The scheduler is disabled for these tests so responses are deterministic; the
stage machine itself is covered by ``test_auto_process.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.models import Clip, Project
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services import auto_process


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(auto_process, "_advance_run", lambda run_id: None)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def project(tmp_path: Path):
    init_db()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"0" * 1024)
    db = SessionLocal()
    try:
        project = Project(
            title="Auto process API project",
            source_type="upload",
            source_path=str(source),
            status="UPLOADED",
        )
        db.add(project)
        db.flush()
        clip = Clip(
            project_id=project.id,
            start=0.0,
            end=20.0,
            duration=20.0,
            title="First clip",
            transcript="Some transcript text for the clip.",
            status="SUGGESTED",
            composite_score=88.0,
        )
        db.add(clip)
        db.commit()
        return project.id, clip.id
    finally:
        db.close()


def test_auto_process_404_before_first_run(client, project):
    project_id, _ = project
    response = client.get(f"/api/projects/{project_id}/auto-process")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "AUTO_PROCESS_NOT_FOUND"


def test_create_run_snapshots_existing_clips(client, project):
    project_id, clip_id = project
    response = client.post(
        f"/api/projects/{project_id}/auto-process",
        json={"config": {"publishing": {"mode": "save_only"}}},
    )
    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "PROCESSING"
    assert payload["total_clips"] == 1
    assert payload["clips"][0]["clip_id"] == clip_id
    assert payload["config"]["publishing"]["mode"] == "save_only"

    fetched = client.get(f"/api/projects/{project_id}/auto-process")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == payload["id"]


def test_second_active_run_is_rejected(client, project):
    project_id, _ = project
    first = client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}})
    assert first.status_code == 202
    second = client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "AUTO_PROCESS_ACTIVE"


def test_invalid_config_is_rejected(client, project):
    project_id, _ = project
    response = client.post(
        f"/api/projects/{project_id}/auto-process",
        json={"config": {"caption": {"unknown_field": True}}},
    )
    assert response.status_code == 422


def test_cancel_run_marks_it_cancelled(client, project):
    project_id, _ = project
    created = client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}}).json()
    response = client.post(f"/api/auto-process/runs/{created['id']}/cancel")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "CANCELLED"
    assert payload["clips"][0]["status"] == "CANCELLED"


def test_manual_publish_on_unrendered_clip_is_conflict(client, project):
    project_id, _ = project
    created = client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}}).json()
    row_id = created["clips"][0]["id"]
    response = client.post(
        f"/api/auto-process/clips/{row_id}/publish",
        json={"platforms": ["youtube"]},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CLIP_NOT_RENDERED"


def test_metadata_edit_persists_per_platform_values(client, project):
    project_id, _ = project
    created = client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}}).json()
    row_id = created["clips"][0]["id"]

    response = client.put(
        f"/api/auto-process/clips/{row_id}/metadata",
        json={
            "youtube": {
                "title": "Edited YouTube title",
                "description": "Edited description",
                "tags": ["shorts"],
                "privacy_status": "unlisted",
            },
            "instagram": {"caption": "Edited caption", "hashtags": ["#reels"]},
        },
    )
    assert response.status_code == 200
    row = response.json()["clips"][0]
    assert row["youtube_metadata"]["title"] == "Edited YouTube title"
    assert row["youtube_metadata"]["privacy_status"] == "unlisted"
    assert row["instagram_metadata"]["caption"] == "Edited caption"


def test_list_runs_filters_by_project(client, project):
    project_id, _ = project
    client.post(f"/api/projects/{project_id}/auto-process", json={"config": {}})
    response = client.get("/api/auto-process/runs", params={"project_id": project_id})
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    assert payload["items"][0]["project_id"] == project_id
