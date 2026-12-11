"""Publishing integration tests.

Provider HTTP calls are fully mocked. No real upload happens, and no test can
mark a job PUBLISHED without a provider response containing an id.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import settings
from app.core.exceptions import ValidationError
from app.core.secrets import decrypt_token, encrypt_token, sign_media_token, verify_media_token
from app.db.models import Clip, OAuthState, Project, PublishJob, SocialAccount, utcnow
from app.db.session import SessionLocal, init_db
from app.schemas.metadata import UploadMetadata
from app.schemas.publishing import InstagramMetadata, PublishRequest, YouTubeMetadata
from app.services.publishing import accounts, instagram, media, oauth, service, youtube
from app.services.publishing.errors import PublishingError, TokenRevokedError
from app.services.video_analyzer import MediaInfo


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def db():
    init_db()
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(autouse=True)
def clean_accounts(db):
    db.query(PublishJob).delete()
    db.query(SocialAccount).delete()
    db.query(OAuthState).delete()
    db.commit()
    yield


def make_clip(db, *, width: int = 1080, height: int = 1920, duration: float = 30.0, size: int = 600_000) -> Clip:
    project = Project(title="Publishing test project")
    db.add(project)
    db.flush()
    clip = Clip(
        project_id=project.id,
        start=0.0,
        end=duration,
        duration=duration,
        title="A test clip",
        status="COMPLETED",
        out_width=width,
        out_height=height,
        file_size=size,
        rendered_at=utcnow(),
    )
    db.add(clip)
    db.flush()
    path = settings.clips_dir / f"{clip.id}.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00" * size)
    clip.output_path = str(path)
    db.commit()
    db.refresh(clip)
    return clip


def make_account(db, platform: str = "youtube", *, username: str = "creator") -> SocialAccount:
    account = accounts.upsert_account(
        db,
        platform,
        profile={
            "platform_user_id": f"{platform}-user",
            "username": username,
            "display_name": username,
            "avatar_url": None,
            "metadata": {"account_type": "BUSINESS"} if platform == "instagram" else {},
        },
        token={
            "access_token": f"{platform}-access",
            "refresh_token": f"{platform}-refresh",
            "expires_in": 3600,
            "scope": "scope-a scope-b",
        },
    )
    return account


def mock_client(transport: httpx.MockTransport):
    def _factory():
        return httpx.Client(transport=transport)

    return _factory


# ---------------------------------------------------------------------------
# Secrets / URLs
# ---------------------------------------------------------------------------


def test_token_encryption_roundtrip_and_tamper():
    encrypted = encrypt_token("super-secret")
    assert encrypted.startswith("fernet:v1:")
    assert "super-secret" not in encrypted
    assert decrypt_token(encrypted) == "super-secret"
    with pytest.raises(ValidationError):
        decrypt_token(encrypted[:-4] + "AAAA")


def test_signed_media_url_roundtrip_and_expiry(db, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://clips.example.test")
    clip = make_clip(db)
    job = PublishJob(
        clip_id=clip.id,
        platform="instagram",
        idempotency_key=f"{clip.id}:instagram:fp",
        render_fingerprint="fp",
        metadata_json={},
    )
    db.add(job)
    db.commit()

    url = media.signed_media_url(clip.id, job.id)
    assert url.startswith("https://clips.example.test/api/publish/media/")
    token = url.rsplit("/", 1)[-1]
    payload = media.verify_media_url_token(token, job_id=job.id)
    assert payload["clip_id"] == clip.id
    assert payload["job_id"] == job.id

    expired = sign_media_token({"clip_id": clip.id, "job_id": job.id, "purpose": "instagram_media"}, ttl_sec=-1)
    with pytest.raises(ValidationError) as excinfo:
        verify_media_token(expired)
    assert excinfo.value.code == "MEDIA_TOKEN_EXPIRED"


def test_signed_media_url_requires_public_https(db, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "")
    clip = make_clip(db)
    with pytest.raises(PublishingError) as excinfo:
        media.signed_media_url(clip.id, "pub_x")
    assert excinfo.value.code == "PUBLIC_BASE_URL_REQUIRED"


# ---------------------------------------------------------------------------
# OAuth state / account lifecycle
# ---------------------------------------------------------------------------


def test_oauth_state_is_single_use(db):
    raw = accounts.create_oauth_state(db, "youtube", "/settings")
    row = db.query(OAuthState).filter(OAuthState.platform == "youtube").one()
    assert row.state_hash != raw
    consumed = accounts.consume_oauth_state(db, "youtube", raw)
    assert consumed.used_at is not None
    with pytest.raises(ValidationError) as excinfo:
        accounts.consume_oauth_state(db, "youtube", raw)
    assert excinfo.value.code == "OAUTH_STATE_USED"


def test_oauth_state_rejects_expired_and_wrong_platform(db):
    raw = accounts.create_oauth_state(db, "youtube")
    row = db.query(OAuthState).one()
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    with pytest.raises(ValidationError) as excinfo:
        accounts.consume_oauth_state(db, "youtube", raw)
    assert excinfo.value.code == "OAUTH_STATE_EXPIRED"

    raw2 = accounts.create_oauth_state(db, "youtube")
    with pytest.raises(ValidationError):
        accounts.consume_oauth_state(db, "instagram", raw2)


def test_account_token_refresh_is_encrypted(db, monkeypatch):
    account = make_account(db, "youtube")
    account.expires_at = utcnow() - timedelta(seconds=10)
    db.commit()

    monkeypatch.setattr(
        oauth,
        "refresh_youtube_token",
        lambda token: {"access_token": "new-access", "expires_in": 3600},
    )
    token = accounts.access_token_for(db, account)
    assert token == "new-access"
    db.refresh(account)
    assert decrypt_token(account.access_token_enc) == "new-access"
    assert account.status == "CONNECTED"


def test_instagram_token_refresh_uses_self_refresh(db, monkeypatch):
    account = make_account(db, "instagram")
    account.expires_at = utcnow() - timedelta(seconds=10)
    db.commit()
    monkeypatch.setattr(
        oauth,
        "refresh_instagram_token",
        lambda token: {"access_token": "ig-new", "expires_in": 5_000_000},
    )
    assert accounts.access_token_for(db, account) == "ig-new"


def test_account_serialization_hides_tokens(db):
    account = make_account(db, "youtube", username="channel")
    payload = accounts.account_to_out(account, "youtube")
    dumped = payload.model_dump_json()
    assert "youtube-access" not in dumped
    assert "youtube-refresh" not in dumped
    assert payload.connected is True
    assert payload.username == "channel"


# ---------------------------------------------------------------------------
# YouTube resumable upload
# ---------------------------------------------------------------------------


def test_youtube_resumable_upload_and_thumbnail(db, monkeypatch):
    clip = make_clip(db, size=600_000)
    monkeypatch.setattr(settings, "youtube_upload_chunk_bytes", 256 * 1024)
    seen: list[tuple[str, str]] = []
    progress: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/session/abc"}
            )
        if request.method == "POST" and request.url.path.endswith("/thumbnails/set"):
            seen.append(("thumbnail", ""))
            return httpx.Response(200, json={"items": []})
        if request.method == "PUT":
            content_range = request.headers.get("content-range", "")
            seen.append(("put", content_range))
            if content_range.startswith("bytes */"):
                return httpx.Response(308, headers={"Range": "bytes=0-0"})
            if content_range.startswith("bytes 0-"):
                return httpx.Response(308, headers={"Range": "bytes=0-262143"})
            if content_range.startswith("bytes 262144-"):
                return httpx.Response(308, headers={"Range": "bytes=0-524287"})
            return httpx.Response(200, json={"id": "video123"})
        return httpx.Response(404)

    thumbnail = settings.thumbnails_dir / "thumb.jpg"
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    thumbnail.write_bytes(b"\xff\xd8\xff\xd9")

    publisher = youtube.YouTubePublisher(
        "token", on_progress=lambda value, message: progress.append(value)
    )
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(
        Path(clip.output_path or ""),
        YouTubeMetadata(title="Title", description="Body", tags=["a"]),
        thumbnail_path=thumbnail,
    )

    assert result.video_id == "video123"
    assert result.url == "https://www.youtube.com/watch?v=video123"
    assert ("thumbnail", "") in seen
    chunk_ranges = [value for kind, value in seen if kind == "put" and value.startswith("bytes ")]
    assert chunk_ranges == [
        "bytes 0-262143/600000",
        "bytes 262144-524287/600000",
        "bytes 524288-599999/600000",
    ]
    assert progress[-1] == 1.0


def test_youtube_resume_starts_from_confirmed_offset(db, monkeypatch):
    clip = make_clip(db, size=600_000)
    monkeypatch.setattr(settings, "youtube_upload_chunk_bytes", 256 * 1024)
    ranges: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            content_range = request.headers.get("content-range", "")
            ranges.append(content_range)
            if content_range == "bytes */600000":
                return httpx.Response(308, headers={"Range": "bytes=0-262143"})
            if content_range.startswith("bytes 262144-"):
                return httpx.Response(308, headers={"Range": "bytes=0-524287"})
            if content_range.startswith("bytes 524288-"):
                return httpx.Response(200, json={"id": "resumed"})
        return httpx.Response(404)

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(
        Path(clip.output_path or ""),
        YouTubeMetadata(title="Title"),
        resume={"session_uri": "https://upload.googleapis.com/session/abc", "bytes_sent": 0},
    )
    assert result.video_id == "resumed"
    assert ranges[0] == "bytes */600000"
    assert "bytes 262144-524287/600000" in ranges
    assert "bytes 524288-599999/600000" in ranges


def test_youtube_401_is_token_expired(db, monkeypatch):
    clip = make_clip(db, size=1024)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "expired"}})

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    with pytest.raises(Exception) as excinfo:
        publisher.upload(Path(clip.output_path or ""), YouTubeMetadata(title="Title"))
    assert excinfo.value.code == "TOKEN_EXPIRED"


def _fast_upload_retries(monkeypatch, sleeps: list[float]) -> None:
    monkeypatch.setattr(settings, "youtube_upload_max_retries", 3)
    monkeypatch.setattr(settings, "youtube_upload_retry_base_sec", 0.01)
    monkeypatch.setattr(settings, "youtube_upload_retry_max_sec", 0.05)
    monkeypatch.setattr(youtube, "_sleep", lambda seconds: sleeps.append(seconds))


def test_youtube_retries_connection_interruption_in_process(db, monkeypatch):
    clip = make_clip(db, size=300_000)
    monkeypatch.setattr(settings, "youtube_upload_chunk_bytes", 256 * 1024)
    sleeps: list[float] = []
    _fast_upload_retries(monkeypatch, sleeps)
    calls = {"chunk": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/session/retry"}
            )
        if request.method == "PUT":
            content_range = request.headers.get("content-range", "")
            if content_range.startswith("bytes 0-"):
                calls["chunk"] += 1
                if calls["chunk"] == 1:
                    raise httpx.ConnectError("connection reset", request=request)
                return httpx.Response(308, headers={"Range": "bytes=0-262143"})
            return httpx.Response(200, json={"id": "retried"})
        return httpx.Response(404)

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(Path(clip.output_path or ""), YouTubeMetadata(title="Title"))
    assert result.video_id == "retried"
    # The same chunk was retried in-process instead of failing the whole job.
    assert calls["chunk"] == 2
    assert sleeps and all(value > 0 for value in sleeps)


def test_youtube_308_without_range_resumes_from_zero(db, monkeypatch):
    clip = make_clip(db, size=300_000)
    monkeypatch.setattr(settings, "youtube_upload_chunk_bytes", 256 * 1024)
    ranges: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            content_range = request.headers.get("content-range", "")
            ranges.append(content_range)
            if content_range.startswith("bytes */"):
                # No Range header: YouTube has accepted zero bytes.
                return httpx.Response(308)
            return httpx.Response(200, json={"id": "from-zero"})
        return httpx.Response(404)

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(
        Path(clip.output_path or ""),
        YouTubeMetadata(title="Title"),
        resume={"session_uri": "https://upload.googleapis.com/session/zero", "bytes_sent": 262144},
    )
    assert result.video_id == "from-zero"
    chunk_ranges = [value for value in ranges if not value.startswith("bytes */")]
    assert chunk_ranges[0].startswith("bytes 0-")


def test_youtube_429_respects_retry_after(db, monkeypatch):
    clip = make_clip(db, size=1024)
    sleeps: list[float] = []
    _fast_upload_retries(monkeypatch, sleeps)
    calls = {"session": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            calls["session"] += 1
            if calls["session"] == 1:
                return httpx.Response(429, headers={"Retry-After": "2"})
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/session/rate"}
            )
        return httpx.Response(200, json={"id": "rate-ok"})

    monkeypatch.setattr(settings, "youtube_upload_retry_max_sec", 5.0)
    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(Path(clip.output_path or ""), YouTubeMetadata(title="Title"))
    assert result.video_id == "rate-ok"
    assert sleeps[0] >= 2.0


def test_youtube_server_errors_are_retried(db, monkeypatch):
    clip = make_clip(db, size=1024)
    sleeps: list[float] = []
    _fast_upload_retries(monkeypatch, sleeps)
    calls = {"session": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            calls["session"] += 1
            if calls["session"] == 1:
                return httpx.Response(503)
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/session/5xx"}
            )
        return httpx.Response(200, json={"id": "server-ok"})

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(Path(clip.output_path or ""), YouTubeMetadata(title="Title"))
    assert result.video_id == "server-ok"
    assert calls["session"] == 2


def test_youtube_expired_session_is_recreated(db, monkeypatch):
    clip = make_clip(db, size=1024)
    sleeps: list[float] = []
    _fast_upload_retries(monkeypatch, sleeps)
    sessions: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and request.headers.get("content-range", "").startswith("bytes */"):
            return httpx.Response(404)
        if request.method == "POST" and request.url.path.endswith("/youtube/v3/videos"):
            sessions.append("created")
            return httpx.Response(
                200, headers={"Location": "https://upload.googleapis.com/session/fresh"}
            )
        if request.method == "PUT":
            return httpx.Response(200, json={"id": "new-session"})
        return httpx.Response(404)

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.upload(
        Path(clip.output_path or ""),
        YouTubeMetadata(title="Title"),
        resume={"session_uri": "https://upload.googleapis.com/session/old", "bytes_sent": 100},
    )
    assert result.video_id == "new-session"
    assert sessions == ["created"]


def test_youtube_permanent_failure_reports_http_status(db, monkeypatch):
    clip = make_clip(db, size=1024)
    sleeps: list[float] = []
    _fast_upload_retries(monkeypatch, sleeps)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    publisher = youtube.YouTubePublisher("token")
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    with pytest.raises(PublishingError) as excinfo:
        publisher.upload(Path(clip.output_path or ""), YouTubeMetadata(title="Title"))
    assert excinfo.value.retryable is True
    assert excinfo.value.http_status == 503
    assert excinfo.value.code == "YOUTUBE_UPLOAD_FAILED"


def test_refresh_revoked_youtube_token_requires_reconnect(monkeypatch):
    monkeypatch.setattr(settings, "youtube_client_id", "client")
    monkeypatch.setattr(settings, "youtube_client_secret", "secret")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "revoked"})

    monkeypatch.setattr(
        oauth, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(TokenRevokedError) as excinfo:
        oauth.refresh_youtube_token("refresh-token")
    assert excinfo.value.code == "YOUTUBE_AUTH_ERROR"
    assert excinfo.value.retryable is False
    assert "Reconnect" in (excinfo.value.hint or "")


# ---------------------------------------------------------------------------
# Instagram container flow
# ---------------------------------------------------------------------------


def test_instagram_container_poll_publish_and_permalink(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://clips.example.test")
    calls: list[str] = []
    statuses = iter(["IN_PROGRESS", "FINISHED"])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(f"{request.method} {path}")
        if request.method == "POST" and path.endswith("/media"):
            return httpx.Response(200, json={"id": "container1"})
        if request.method == "GET" and path.endswith("/container1"):
            return httpx.Response(200, json={"status_code": next(statuses, "FINISHED")})
        if request.method == "GET" and path.endswith("/user123/media"):
            return httpx.Response(200, json={"data": []})
        if request.method == "POST" and path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "media1"})
        if request.method == "GET" and path.endswith("/media1"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/p/abc/"})
        return httpx.Response(404, json={"error": {"message": f"unexpected {path}"}})

    publisher = instagram.InstagramPublisher("token", "user123", sleep_fn=lambda _: None)
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.publish(
        "https://clips.example.test/api/publish/media/token",
        InstagramMetadata(caption="Hello", hashtags=["#one"]),
    )
    assert result.media_id == "media1"
    assert result.url == "https://www.instagram.com/p/abc/"
    assert any("media_publish" in call for call in calls)
    assert any("container1" in call for call in calls)


def test_instagram_ambiguous_publish_finds_existing_media(monkeypatch):
    now = datetime.now(timezone.utc).isoformat()
    publish_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal publish_called
        path = request.url.path
        if request.method == "GET" and path.endswith("/user123/media"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "new1", "permalink": "https://instagram.com/p/new1", "timestamp": now}
                    ]
                },
            )
        if request.method == "POST" and path.endswith("/media_publish"):
            publish_called = True
            return httpx.Response(200, json={"id": "duplicate"})
        return httpx.Response(404)

    publisher = instagram.InstagramPublisher("token", "user123", sleep_fn=lambda _: None)
    monkeypatch.setattr(publisher, "_client", mock_client(httpx.MockTransport(handler)))
    result = publisher.publish(
        "https://clips.example.test/video.mp4",
        InstagramMetadata(caption="Hello"),
        resume={
            "container_id": "container1",
            "publish_requested": True,
            "publish_requested_at": now,
            "known_media_ids": ["old1"],
        },
    )
    assert result.media_id == "new1"
    assert publish_called is False


def test_instagram_rejects_localhost_media_url():
    publisher = instagram.InstagramPublisher("token", "user123", sleep_fn=lambda _: None)
    with pytest.raises(PublishingError) as excinfo:
        publisher.create_container("http://localhost:8000/clip.mp4", InstagramMetadata(caption="x"))
    assert excinfo.value.code == "PUBLIC_BASE_URL_REQUIRED"


# ---------------------------------------------------------------------------
# Service: idempotency, partial failure, retry, recovery
# ---------------------------------------------------------------------------


def _ok_compat(platform: str) -> media.MediaCompatibility:
    return media.MediaCompatibility(platform=platform, ok=True)


def test_enqueue_is_idempotent_and_preserves_published(db, monkeypatch):
    clip = make_clip(db)
    make_account(db, "youtube")
    make_account(db, "instagram")
    monkeypatch.setattr(settings, "public_base_url", "https://clips.example.test")
    monkeypatch.setattr(service, "notify", lambda: None)
    monkeypatch.setattr(service.media, "check_platform", lambda clip, platform: _ok_compat(platform))
    monkeypatch.setattr(service.media, "render_fingerprint", lambda clip: "fp-fixed")

    request = PublishRequest(
        platforms=["youtube", "instagram"],
        youtube=YouTubeMetadata(title="Title", description="Body"),
        instagram=InstagramMetadata(caption="Caption"),
    )
    first = service.enqueue_publish(db, clip, request)
    assert {job.platform for job in first} == {"youtube", "instagram"}
    assert db.query(PublishJob).count() == 2

    # A second request for the same render reuses the rows.
    service.enqueue_publish(db, clip, request)
    assert db.query(PublishJob).count() == 2

    youtube_job = db.query(PublishJob).filter(PublishJob.platform == "youtube").one()
    instagram_job = db.query(PublishJob).filter(PublishJob.platform == "instagram").one()
    youtube_job.status = "PUBLISHED"
    youtube_job.remote_id = "vid1"
    youtube_job.resume_json = {}
    instagram_job.status = "FAILED"
    instagram_job.resume_json = {"container_id": "container1"}
    db.commit()

    jobs = service.enqueue_publish(db, clip, request)
    assert db.query(PublishJob).count() == 2
    assert {job.platform for job in jobs} == {"youtube", "instagram"}
    db.expire_all()
    youtube_job = db.query(PublishJob).filter(PublishJob.platform == "youtube").one()
    instagram_job = db.query(PublishJob).filter(PublishJob.platform == "instagram").one()
    assert youtube_job.status == "PUBLISHED"
    assert instagram_job.status == "QUEUED"
    assert instagram_job.resume_json == {"container_id": "container1"}


def test_retry_keeps_same_job_and_resume(db, monkeypatch):
    clip = make_clip(db)
    make_account(db, "youtube")
    monkeypatch.setattr(settings, "public_base_url", "https://clips.example.test")
    monkeypatch.setattr(service, "notify", lambda: None)
    monkeypatch.setattr(service.media, "check_platform", lambda clip, platform: _ok_compat(platform))
    monkeypatch.setattr(service.media, "render_fingerprint", lambda clip: "fp-fixed")

    request = PublishRequest(platforms=["youtube"], youtube=YouTubeMetadata(title="Title"))
    job = service.enqueue_publish(db, clip, request)[0]
    job.status = "FAILED"
    job.attempts = 4
    job.resume_json = {"session_uri": "https://upload.googleapis.com/session/x", "bytes_sent": 262144}
    db.commit()

    retried = service.retry_job(db, job.id)
    assert retried.id == job.id
    assert retried.status == "QUEUED"
    assert retried.attempts == 0
    assert retried.retry_count == 1
    assert retried.resume_json["bytes_sent"] == 262144
    assert db.query(PublishJob).count() == 1


def test_retry_refuses_changed_render(db, monkeypatch):
    clip = make_clip(db)
    make_account(db, "youtube")
    monkeypatch.setattr(settings, "public_base_url", "https://clips.example.test")
    monkeypatch.setattr(service, "notify", lambda: None)
    monkeypatch.setattr(service.media, "check_platform", lambda clip, platform: _ok_compat(platform))
    monkeypatch.setattr(service.media, "render_fingerprint", lambda clip: "fp-old")

    job = service.enqueue_publish(
        db, clip, PublishRequest(platforms=["youtube"], youtube=YouTubeMetadata(title="T"))
    )[0]
    job.status = "FAILED"
    db.commit()
    monkeypatch.setattr(service.media, "render_fingerprint", lambda clip: "fp-new")
    with pytest.raises(Exception) as excinfo:
        service.retry_job(db, job.id)
    assert excinfo.value.code == "RENDER_CHANGED"


def test_failure_backoff_then_terminal(db, monkeypatch):
    clip = make_clip(db)
    job = PublishJob(
        clip_id=clip.id,
        platform="youtube",
        idempotency_key="k1",
        render_fingerprint="fp",
        max_attempts=2,
        metadata_json={},
    )
    db.add(job)
    db.commit()

    service._finish_failure(job.id, PublishingError("boom", platform="youtube", retryable=True))
    db.expire_all()
    job = db.get(PublishJob, job.id)
    assert job.status == "QUEUED"
    assert job.attempts == 1
    assert job.next_attempt_at is not None

    service._finish_failure(job.id, PublishingError("boom", platform="youtube", retryable=True))
    db.expire_all()
    job = db.get(PublishJob, job.id)
    assert job.status == "FAILED"
    assert job.attempts == 2
    assert job.finished_at is not None


def test_failure_non_retryable_is_terminal(db):
    clip = make_clip(db)
    job = PublishJob(
        clip_id=clip.id,
        platform="instagram",
        idempotency_key="k2",
        render_fingerprint="fp",
        metadata_json={},
    )
    db.add(job)
    db.commit()
    service._finish_failure(
        job.id, PublishingError("bad", platform="instagram", retryable=False)
    )
    db.expire_all()
    job = db.get(PublishJob, job.id)
    assert job.status == "FAILED"
    assert job.attempts == 1


def test_failure_retry_respects_retry_after_and_reports_resume(db):
    clip = make_clip(db)
    job = PublishJob(
        clip_id=clip.id,
        platform="youtube",
        idempotency_key="k-retry-after",
        render_fingerprint="fp",
        max_attempts=3,
        resume_json={"session_uri": "https://upload.googleapis.com/session/x", "bytes_sent": 10},
        metadata_json={},
    )
    db.add(job)
    db.commit()

    service._finish_failure(
        job.id,
        PublishingError(
            "YouTube is rate limiting uploads.",
            platform="youtube",
            retryable=True,
            retry_after=120.0,
            http_status=429,
            category="rate_limit",
        ),
    )
    db.expire_all()
    job = db.get(PublishJob, job.id)
    assert job.status == "QUEUED"
    assert job.stage == "RETRY_WAIT"
    assert job.next_attempt_at is not None
    delay = (service._aware(job.next_attempt_at) - utcnow()).total_seconds()
    assert 100 <= delay <= 125
    assert "Resuming" in job.message


def test_scheduler_claim_is_atomic_and_skips_finished(db):
    clip = make_clip(db)
    queued = PublishJob(
        clip_id=clip.id,
        platform="youtube",
        status="QUEUED",
        idempotency_key="k-claim",
        render_fingerprint="fp",
        metadata_json={},
    )
    published = PublishJob(
        clip_id=clip.id,
        platform="instagram",
        status="PUBLISHED",
        idempotency_key="k-published",
        render_fingerprint="fp",
        metadata_json={},
    )
    db.add_all([queued, published])
    db.commit()

    scheduler = service.PublishScheduler()
    assert scheduler._claim() == queued.id
    # The atomic status transition prevents a second worker from claiming it.
    assert scheduler._claim() is None


def test_scheduler_recovers_interrupted_jobs(db):
    clip = make_clip(db)
    job = PublishJob(
        clip_id=clip.id,
        platform="instagram",
        status="PROCESSING",
        idempotency_key="k3",
        render_fingerprint="fp",
        resume_json={"container_id": "c1"},
        metadata_json={},
    )
    cancelled = PublishJob(
        clip_id=clip.id,
        platform="youtube",
        status="UPLOADING",
        idempotency_key="k4",
        render_fingerprint="fp",
        cancel_requested=True,
        metadata_json={},
    )
    db.add_all([job, cancelled])
    db.commit()

    service.PublishScheduler()._recover()
    db.expire_all()
    job = db.get(PublishJob, job.id)
    cancelled = db.get(PublishJob, cancelled.id)
    assert job.status == "QUEUED"
    assert job.resume_json == {"container_id": "c1"}
    assert cancelled.status == "CANCELLED"


# ---------------------------------------------------------------------------
# Metadata mapping / compatibility
# ---------------------------------------------------------------------------


def test_metadata_mapping_adapts_for_each_platform(db):
    clip = make_clip(db)
    clip.upload_metadata_json = UploadMetadata(
        titles=["Best title"],
        description="A body line with #inline.\n\n#one #two",
        tags=["alpha", "beta"],
        hashtags=["#one", "#two"],
        keywords={"primary": ["keyword"]},
    ).model_dump(mode="json")
    db.commit()
    db.refresh(clip)

    youtube_metadata = service.default_youtube_metadata(clip)
    assert youtube_metadata.title == "Best title"
    assert youtube_metadata.display_title == "Best title"
    assert "alpha" in youtube_metadata.tags
    assert "#one" in youtube_metadata.description

    instagram_metadata = service.default_instagram_metadata(clip)
    assert "A body line" in instagram_metadata.caption
    assert "#one" in instagram_metadata.caption
    assert "#two" in instagram_metadata.caption
    assert "#inline" not in instagram_metadata.caption
    assert instagram_metadata.hashtags == ["#one", "#two"]
    # Instagram has no upload title field; the generated history label is
    # separate and never folded into the caption.
    assert instagram_metadata.display_title == "Best title"
    assert "title" not in instagram_metadata.model_dump()


def test_publish_history_display_title_for_youtube_and_instagram(db):
    clip = make_clip(db)
    clip.upload_metadata_json = UploadMetadata(
        titles=["A very specific generated title"],
        description="A useful body line.\n\n#one #two",
        tags=["alpha"],
        hashtags=["#one", "#two"],
    ).model_dump(mode="json")
    db.commit()
    db.refresh(clip)

    for platform, payload in (
        ("youtube", service.default_youtube_metadata(clip).model_dump(mode="json")),
        ("instagram", service.default_instagram_metadata(clip).model_dump(mode="json")),
    ):
        job = PublishJob(
            clip_id=clip.id,
            platform=platform,
            idempotency_key=f"{clip.id}:{platform}:display-title-test",
            render_fingerprint="display-title-test",
            metadata_json=payload,
        )
        db.add(job)
        db.flush()
        assert service.serialize_job(db, job).display_title == "A very specific generated title"

    legacy = PublishJob(
        clip_id=clip.id,
        platform="instagram",
        idempotency_key=f"{clip.id}:instagram:legacy",
        render_fingerprint="legacy",
        metadata_json={"caption": "Legacy caption first line\n\n#old"},
    )
    db.add(legacy)
    db.flush()
    assert service.serialize_job(db, legacy).display_title == "Legacy caption first line"


def _media_info(width: int, height: int, duration: float = 30.0) -> MediaInfo:
    return MediaInfo(
        duration=duration,
        width=width,
        height=height,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac",
        audio_channels=2,
        sample_rate=48000,
        has_audio=True,
        size_bytes=1024,
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
    )


def test_compatibility_rejects_landscape_for_both_platforms(db, monkeypatch):
    clip = make_clip(db, width=1920, height=1080)
    monkeypatch.setattr(media, "probe_for_publish", lambda path: _media_info(1920, 1080))
    assert media.check_platform(clip, "youtube").ok is False
    assert media.check_platform(clip, "instagram").ok is False


def test_compatibility_accepts_vertical_reels(db, monkeypatch):
    clip = make_clip(db, width=1080, height=1920)
    monkeypatch.setattr(media, "probe_for_publish", lambda path: _media_info(1080, 1920))
    youtube_result = media.check_platform(clip, "youtube")
    instagram_result = media.check_platform(clip, "instagram")
    assert youtube_result.ok is True
    assert instagram_result.ok is True


def test_compatibility_rejects_long_reel(db, monkeypatch):
    clip = make_clip(db, width=1080, height=1920)
    monkeypatch.setattr(media, "probe_for_publish", lambda path: _media_info(1080, 1920, 901))
    result = media.check_platform(clip, "instagram")
    assert result.ok is False
    assert any("15 minutes" in error for error in result.errors)
