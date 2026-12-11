"""HTTP-level tests for connected accounts and publishing endpoints.

These cover the request/response contract the frontend depends on. No provider
network call is made: unconfigured OAuth and missing accounts fail before any
outbound request, and media probing is stubbed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.models import Clip, Project, utcnow
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services.publishing import media
from app.services.video_analyzer import MediaInfo


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def clip():
    init_db()
    db = SessionLocal()
    try:
        project = Project(title="API publishing test project")
        db.add(project)
        db.flush()
        clip = Clip(
            project_id=project.id,
            start=0.0,
            end=30.0,
            duration=30.0,
            title="API test clip",
            status="COMPLETED",
            out_width=1080,
            out_height=1920,
            file_size=600_000,
            rendered_at=utcnow(),
        )
        db.add(clip)
        db.flush()
        path = settings.clips_dir / f"{clip.id}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00" * 600_000)
        clip.output_path = str(path)
        db.commit()
        db.refresh(clip)
        clip_id, project_id = clip.id, project.id
    finally:
        db.close()
    yield clip_id
    cleanup = SessionLocal()
    try:
        cleanup.query(Clip).filter(Clip.id == clip_id).delete()
        cleanup.query(Project).filter(Project.id == project_id).delete()
        cleanup.commit()
    finally:
        cleanup.close()
    for extension in media.THUMBNAIL_EXTENSIONS:
        (settings.publish_thumbnails_dir / f"{clip_id}{extension}").unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def stub_probe(monkeypatch):
    info = MediaInfo(
        duration=30.0,
        width=1080,
        height=1920,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac",
        audio_channels=2,
        sample_rate=48_000,
        has_audio=True,
        size_bytes=600_000,
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
    )
    monkeypatch.setattr(media, "probe_for_publish", lambda path: info)


def test_accounts_endpoint_lists_both_platforms_without_secrets(client):
    response = client.get("/api/accounts")
    assert response.status_code == 200
    payload = response.json()
    platforms = {item["platform"] for item in payload["items"]}
    assert platforms == {"youtube", "instagram"}
    assert "public_base_url_configured" in payload
    assert "instagram_media_ready" in payload
    for item in payload["items"]:
        assert "access_token" not in item
        assert "refresh_token" not in item
        assert item["required_scopes"]


def test_oauth_connect_rejects_unconfigured_platform(client, monkeypatch):
    # A developer's backend/.env may hold real credentials; blank them so this
    # test always exercises the unconfigured branch.
    monkeypatch.setattr(settings, "youtube_client_id", "")
    monkeypatch.setattr(settings, "youtube_client_secret", "")
    response = client.post("/api/accounts/youtube/connect", json={"return_path": "/settings"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "PLATFORM_NOT_CONFIGURED"


def test_publish_defaults_returns_platform_metadata(client, clip):
    response = client.get(f"/api/clips/{clip}/publish")
    assert response.status_code == 200
    payload = response.json()
    assert payload["clip_id"] == clip
    assert payload["rendered"] is True
    assert payload["youtube"]["title"]
    assert isinstance(payload["youtube"]["tags"], list)
    assert payload["instagram"]["caption"]
    assert payload["youtube_compatibility"]["ok"] is True
    assert payload["instagram_compatibility"]["ok"] is True
    assert payload["youtube_categories"]


def test_publish_requires_connected_account(client, clip):
    response = client.post(
        f"/api/clips/{clip}/publish",
        json={
            "platforms": ["youtube"],
            "youtube": {
                "title": "A clip",
                "description": "Description",
                "tags": [],
                "category_id": "22",
                "privacy_status": "private",
                "made_for_kids": False,
                "use_custom_thumbnail": True,
            },
            "instagram": None,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "ACCOUNT_NOT_CONNECTED"


def test_public_publish_requires_confirmation(client, clip):
    response = client.post(
        f"/api/clips/{clip}/publish",
        json={
            "platforms": ["youtube"],
            "youtube": {
                "title": "A public clip",
                "description": "",
                "tags": [],
                "category_id": "22",
                "privacy_status": "public",
                "made_for_kids": False,
                "use_custom_thumbnail": True,
            },
            "instagram": None,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PUBLIC_CONFIRM_REQUIRED"


def test_custom_thumbnail_upload_serve_and_delete(client, clip):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    uploaded = client.post(
        f"/api/clips/{clip}/publish/thumbnail",
        files={"file": ("thumb.png", png, "image/png")},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["thumbnail_url"].startswith(f"/api/clips/{clip}/publish/thumbnail")

    served = client.get(f"/api/clips/{clip}/publish/thumbnail")
    assert served.status_code == 200
    assert served.content == png
    assert served.headers["content-type"].startswith("image/png")

    deleted = client.delete(f"/api/clips/{clip}/publish/thumbnail")
    assert deleted.status_code == 200
    assert "removed" in deleted.json()["message"].lower()
    assert client.get(f"/api/clips/{clip}/publish/thumbnail").status_code == 404


def test_custom_thumbnail_rejects_non_image(client, clip):
    response = client.post(
        f"/api/clips/{clip}/publish/thumbnail",
        files={"file": ("thumb.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "THUMBNAIL_FORMAT"


def test_publish_jobs_list_validates_filters(client):
    bad_platform = client.get("/api/publish/jobs", params={"platform": "tiktok"})
    assert bad_platform.status_code == 422
    assert bad_platform.json()["error"]["code"] == "UNKNOWN_PLATFORM"

    bad_status = client.get("/api/publish/jobs", params={"status": "DONE"})
    assert bad_status.status_code == 422
    assert bad_status.json()["error"]["code"] == "UNKNOWN_STATUS"

    ok = client.get("/api/publish/jobs", params={"limit": 5})
    assert ok.status_code == 200
    assert "items" in ok.json()
