"""YouTube Data API v3 resumable uploads.

The upload is split into 256 KiB-aligned chunks so an interrupted connection can
resume from the byte offset YouTube reports in the ``Range`` header instead of
restarting a multi-hundred-megabyte transfer. The resumable session URI is
persisted by the caller between attempts.

Reliability model:

* one HTTP client (and therefore one connection pool) per upload;
* each request is retried in-process with exponential backoff + jitter for
  connection errors, timeouts, 408, 429 and 5xx, honouring ``Retry-After``;
* the upload resumes from the last byte YouTube confirmed, and an expired
  session is recreated instead of failing the whole job;
* a completed response is never guessed: the video id must come from YouTube.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.core.exceptions import CancelledError
from app.core.logging import get_logger
from app.schemas.publishing import YouTubeMetadata
from app.services.publishing.errors import PublishingError, TokenExpiredError, redact
from app.services.publishing.mapping import build_youtube_payload

logger = get_logger("services.publishing.youtube")

YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
YOUTUBE_WATCH_URL = "https://www.youtube.com/watch?v="
CHUNK_ALIGNMENT = 256 * 1024
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}

ProgressCallback = Callable[[float, str], None]
ResumeCallback = Callable[[dict[str, Any]], None]
StageCallback = Callable[[str, str], None]

# Indirection so tests can replace sleeping without patching the time module.
_sleep = time.sleep


@dataclass
class YouTubeUploadResult:
    video_id: str
    url: str
    resume: dict[str, Any] = field(default_factory=dict)


def _chunk_size() -> int:
    configured = int(settings.youtube_upload_chunk_bytes)
    return max(CHUNK_ALIGNMENT, (configured // CHUNK_ALIGNMENT) * CHUNK_ALIGNMENT)


def _trusted_session_uri(uri: str) -> bool:
    """Only follow resumable session URIs issued by Google."""
    try:
        parsed = urlparse(uri)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in ("googleapis.com", "googleusercontent.com", "youtube.com")
    )


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After") or response.headers.get("retry-after")
    if not raw:
        return None
    raw = raw.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())


def _backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    """Equal-jitter exponential backoff, capped by configuration."""
    base = float(settings.youtube_upload_retry_base_sec)
    cap = float(settings.youtube_upload_retry_max_sec)
    exponential = min(cap, base * (2 ** max(0, attempt - 1)))
    delay = random.uniform(exponential * 0.5, exponential)
    if retry_after is not None:
        # Never ignore a server-supplied cool-down.
        delay = max(delay, retry_after)
    return delay


def _youtube_error(
    response: httpx.Response,
    fallback: str,
    *,
    retry_after: float | None = None,
) -> PublishingError:
    message = fallback
    reason = ""
    detail: dict[str, Any] = {"status": response.status_code}
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or fallback)
            errors = error.get("errors") or []
            if errors and isinstance(errors[0], dict):
                reason = str(errors[0].get("reason") or "")
            detail.update({"reason": reason, "errors": errors[:3]})

    retryable = response.status_code >= 500 or response.status_code in (408, 429)
    hint = "Try again. The upload resumes from the last confirmed byte."
    code = "YOUTUBE_UPLOAD_FAILED"
    category = "transient" if retryable else "provider"
    if reason in {"quotaExceeded", "dailyLimitExceeded"}:
        retryable = False
        code = "YOUTUBE_QUOTA_EXCEEDED"
        category = "quota"
        hint = "The YouTube Data API daily quota is exhausted. Wait for the quota reset or use another project."
    elif reason in {"uploadLimitExceeded", "youtubeSignupRequired", "accountDelegationForbidden"}:
        retryable = False
        code = f"YOUTUBE_{reason.upper()}"
        category = "account"
        hint = "This channel cannot upload right now. Verify the channel in YouTube Studio and try again."
    elif response.status_code == 400:
        retryable = False
        code = "YOUTUBE_INVALID_REQUEST"
        category = "invalid_request"
        hint = "Check the title, description and category, then try again."
    elif response.status_code == 403:
        retryable = False
        code = "YOUTUBE_FORBIDDEN"
        category = "forbidden"
        hint = "Reconnect the channel and make sure the Google account can upload to it."
    elif response.status_code == 429:
        code = "YOUTUBE_RATE_LIMITED"
        category = "rate_limit"
        hint = "YouTube is rate limiting uploads. ClipForge will wait and resume automatically."

    return PublishingError(
        message,
        platform="youtube",
        retryable=retryable,
        detail=detail,
        hint=hint,
        code=code,
        retry_after=retry_after,
        http_status=response.status_code,
        category=category,
    )


def _raise_if_cancelled(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Publishing was cancelled.", code="PUBLISH_CANCELLED")


class YouTubePublisher:
    def __init__(
        self,
        access_token: str,
        *,
        on_progress: ProgressCallback | None = None,
        on_resume: ResumeCallback | None = None,
        on_stage: StageCallback | None = None,
        cancel_event=None,
    ):
        self._token = access_token
        self._on_progress = on_progress
        self._on_resume = on_resume
        self._on_stage = on_stage
        self._cancel_event = cancel_event

    # -- helpers ---------------------------------------------------------

    def _progress(self, value: float, message: str) -> None:
        if self._on_progress is not None:
            self._on_progress(max(0.0, min(1.0, value)), message)

    def _stage(self, stage: str, message: str) -> None:
        if self._on_stage is not None:
            self._on_stage(stage, message)

    def _persist_resume(self, resume: dict[str, Any]) -> None:
        if self._on_resume is not None:
            self._on_resume(dict(resume))

    def _client(self) -> httpx.Client:
        timeout = httpx.Timeout(
            float(settings.youtube_upload_timeout_sec),
            connect=float(settings.youtube_upload_connect_timeout_sec),
            read=float(settings.youtube_upload_timeout_sec),
            write=float(settings.youtube_upload_timeout_sec),
        )
        return httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def _retry_stage(self, attempt: int, total: int, reason: str, delay: float) -> None:
        message = (
            f"{reason} — retrying in {delay:.0f}s "
            f"(attempt {attempt + 1} of {total})"
        )
        self._stage("RETRY_WAIT", message)
        logger.warning(
            "YouTube upload request failed: attempt=%s/%s reason=%s delay=%.1fs",
            attempt,
            total,
            reason,
            delay,
        )

    def _request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        content: bytes,
        params: dict[str, str] | None = None,
        label: str = "request",
    ) -> httpx.Response:
        """Send one provider request with in-process retries.

        401/403/404/400 are returned to the caller so it can refresh a token or
        recreate a session; only transient transport/server failures are retried.
        """
        total = max(1, int(settings.youtube_upload_max_retries))
        last_exc: httpx.HTTPError | None = None

        for attempt in range(1, total + 1):
            _raise_if_cancelled(self._cancel_event)
            try:
                response = client.request(
                    method, url, headers=headers, content=content, params=params
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= total:
                    break
                delay = _backoff_delay(attempt)
                self._retry_stage(attempt, total, "Connection interrupted", delay)
                _sleep(delay)
                continue

            if response.status_code in RETRYABLE_STATUS:
                retry_after = _retry_after_seconds(response)
                if attempt >= total:
                    raise _youtube_error(
                        response,
                        "YouTube is temporarily unavailable.",
                        retry_after=retry_after,
                    )
                delay = _backoff_delay(attempt, retry_after)
                if delay > float(settings.youtube_upload_retry_max_sec):
                    # Too long to hold a worker; let the durable job scheduler
                    # wait and resume instead of sleeping in-process.
                    raise _youtube_error(
                        response,
                        "YouTube asked ClipForge to slow down.",
                        retry_after=delay,
                    )
                self._retry_stage(
                    attempt, total, f"YouTube returned HTTP {response.status_code}", delay
                )
                _sleep(delay)
                continue

            return response

        raise PublishingError(
            "The connection to YouTube was interrupted.",
            platform="youtube",
            retryable=True,
            detail=redact(last_exc),
            hint="The upload will resume from the last confirmed byte.",
            code="YOUTUBE_NETWORK_ERROR",
            category="network",
        ) from last_exc

    # -- session ---------------------------------------------------------

    def _create_session(
        self, client: httpx.Client, size: int, metadata: YouTubeMetadata
    ) -> str:
        body = build_youtube_payload(metadata)
        headers = {
            **self._headers(),
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": "video/mp4",
        }
        response = self._request(
            client,
            "POST",
            YOUTUBE_UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers=headers,
            content=json.dumps(body).encode("utf-8"),
            label="session",
        )

        if response.status_code == 401:
            raise TokenExpiredError("youtube")
        if response.status_code >= 400:
            raise _youtube_error(response, "YouTube rejected the upload request.")

        session_uri = response.headers.get("Location") or response.headers.get("location") or ""
        if not session_uri or not _trusted_session_uri(session_uri):
            raise PublishingError(
                "YouTube did not return a valid upload session.",
                platform="youtube",
                retryable=True,
                hint="Try again. If this repeats, reconnect the channel.",
                code="YOUTUBE_SESSION_INVALID",
                http_status=response.status_code,
                category="session",
            )
        return session_uri

    def _query_offset(
        self, client: httpx.Client, session_uri: str, size: int
    ) -> tuple[int, dict[str, Any] | None]:
        """Ask YouTube how many bytes it already has for this session."""
        headers = {
            "Content-Range": f"bytes */{size}",
            "Content-Length": "0",
        }
        response = self._request(
            client, "PUT", session_uri, headers=headers, content=b"", label="query"
        )

        if response.status_code in (200, 201):
            return size, self._parse_completed(response)
        if response.status_code == 308:
            return self._range_offset(response), None
        if response.status_code == 404:
            raise PublishingError(
                "The previous YouTube upload session expired.",
                platform="youtube",
                retryable=True,
                hint="ClipForge will start a new upload session automatically.",
                code="YOUTUBE_SESSION_EXPIRED",
                http_status=404,
                category="session",
            )
        if response.status_code == 401:
            raise TokenExpiredError("youtube")
        if response.status_code >= 400:
            raise _youtube_error(response, "YouTube rejected the upload status query.")
        return 0, None

    @staticmethod
    def _range_offset(response: httpx.Response) -> int:
        """Return the next byte YouTube expects.

        A 308 without a ``Range`` header means the server has not accepted any
        bytes yet, so the correct offset is 0 (not ``end + 1``).
        """
        value = response.headers.get("Range") or response.headers.get("range") or ""
        # Example: bytes=0-8388607  ->  next offset is 8388608
        try:
            _, span = value.split("=", 1)
            _, end = span.split("-", 1)
            return max(0, int(end) + 1)
        except (ValueError, AttributeError):
            return 0

    @staticmethod
    def _parse_completed(response: httpx.Response) -> dict[str, Any] | None:
        try:
            payload = response.json()
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    # -- upload ----------------------------------------------------------

    def upload(
        self,
        path: Path,
        metadata: YouTubeMetadata,
        *,
        resume: dict[str, Any] | None = None,
        thumbnail_path: Path | None = None,
    ) -> YouTubeUploadResult:
        size = path.stat().st_size
        if size <= 0:
            raise PublishingError(
                "The rendered file is empty.",
                platform="youtube",
                retryable=False,
                hint="Render the clip again.",
                code="RENDER_FILE_EMPTY",
                category="invalid_request",
            )

        # One client per upload keeps the TCP/TLS connection alive across
        # chunks and retries instead of reconnecting for every 8 MiB.
        with self._client() as client:
            return self._upload(client, path, metadata, size, dict(resume or {}), thumbnail_path)

    def _upload(
        self,
        client: httpx.Client,
        path: Path,
        metadata: YouTubeMetadata,
        size: int,
        resume: dict[str, Any],
        thumbnail_path: Path | None,
    ) -> YouTubeUploadResult:
        session_uri = str(resume.get("session_uri") or "")
        offset = int(resume.get("bytes_sent") or 0)

        if session_uri and not _trusted_session_uri(session_uri):
            session_uri = ""
            offset = 0

        if session_uri:
            ratio = min(1.0, offset / size) if size else 0.0
            self._stage(
                "RESUMING",
                f"Resuming YouTube upload at {ratio * 100:.0f}% "
                f"({offset}/{size} bytes confirmed)",
            )
            try:
                confirmed, completed = self._query_offset(client, session_uri, size)
            except PublishingError as exc:
                if exc.code != "YOUTUBE_SESSION_EXPIRED":
                    raise
                # The session is gone and cannot contain a completed upload
                # (that would return 200), so a new session is safe.
                logger.warning("YouTube upload session expired; starting a new session")
                self._persist_resume({})
                session_uri = ""
                offset = 0
            else:
                offset = confirmed
                if completed is not None:
                    return self._finish(client, completed, thumbnail_path)

        if not session_uri:
            self._stage("UPLOADING", "Creating YouTube upload session")
            self._progress(0.02, "Creating YouTube upload session")
            session_uri = self._create_session(client, size, metadata)
            offset = 0
            self._persist_resume({"session_uri": session_uri, "bytes_sent": offset})

        chunk_size = _chunk_size()
        stalled = 0
        with path.open("rb") as handle:
            while offset < size:
                _raise_if_cancelled(self._cancel_event)
                handle.seek(offset)
                chunk = handle.read(min(chunk_size, size - offset))
                if not chunk:
                    break
                start = offset
                end = offset + len(chunk) - 1
                headers = {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                }
                response = self._request(
                    client,
                    "PUT",
                    session_uri,
                    headers=headers,
                    content=chunk,
                    label="chunk",
                )

                if response.status_code in (200, 201):
                    completed = self._parse_completed(response)
                    if completed is None:
                        # The bytes were accepted but the id was lost. Retrying
                        # blindly could create a duplicate video.
                        raise PublishingError(
                            "YouTube accepted the upload but returned no video id.",
                            platform="youtube",
                            retryable=False,
                            uncertain=True,
                            hint="Check YouTube Studio before retrying to avoid a duplicate upload.",
                            code="YOUTUBE_INVALID_RESPONSE",
                            http_status=response.status_code,
                            category="invalid_response",
                        )
                    self._stage("FINALIZING", "Finalizing YouTube upload")
                    self._progress(0.95, "Finalizing YouTube upload")
                    return self._finish(client, completed, thumbnail_path)

                if response.status_code == 308:
                    new_offset = self._range_offset(response)
                    if new_offset < offset:
                        # YouTube reports fewer confirmed bytes than we assumed;
                        # trust the server and resume from there.
                        offset = new_offset
                        stalled = 0
                        self._persist_resume({"session_uri": session_uri, "bytes_sent": offset})
                        self._stage(
                            "RESUMING",
                            f"Resuming YouTube upload at {offset / size * 100:.0f}%",
                        )
                        continue
                    if new_offset <= offset:
                        stalled += 1
                        if stalled >= 3:
                            confirmed, completed = self._query_offset(client, session_uri, size)
                            if completed is not None:
                                return self._finish(client, completed, thumbnail_path)
                            if confirmed > offset:
                                offset = confirmed
                                stalled = 0
                                self._persist_resume(
                                    {"session_uri": session_uri, "bytes_sent": offset}
                                )
                                continue
                            raise PublishingError(
                                "YouTube stopped accepting upload data.",
                                platform="youtube",
                                retryable=True,
                                detail={"confirmed_bytes": offset, "size": size},
                                hint="The upload will resume from the confirmed byte.",
                                code="YOUTUBE_UPLOAD_STALLED",
                                category="stalled",
                            )
                        delay = min(2.0, _backoff_delay(stalled))
                        self._stage(
                            "RETRY_WAIT",
                            f"YouTube has not confirmed the chunk yet — retrying in {delay:.0f}s",
                        )
                        _sleep(delay)
                        continue
                    stalled = 0
                    offset = new_offset
                    self._persist_resume({"session_uri": session_uri, "bytes_sent": offset})
                    ratio = offset / size if size else 0.0
                    self._progress(
                        0.05 + ratio * 0.88, f"Uploading to YouTube · {ratio * 100:.0f}%"
                    )
                    continue

                if response.status_code == 401:
                    raise TokenExpiredError("youtube")
                if response.status_code == 404:
                    # Session expired mid-upload. Recreate it in this attempt so
                    # the job does not have to wait for the next scheduler pass.
                    logger.warning("YouTube upload session expired mid-upload; recreating")
                    self._persist_resume({})
                    self._stage("RESUMING", "Upload session expired — starting a new session")
                    session_uri = self._create_session(client, size, metadata)
                    offset = 0
                    stalled = 0
                    self._persist_resume({"session_uri": session_uri, "bytes_sent": 0})
                    continue
                raise _youtube_error(response, "YouTube rejected an upload chunk.")

        # The loop only exits when the file is exhausted without a final
        # response; ask YouTube once more instead of assuming success.
        confirmed, completed = self._query_offset(client, session_uri, size)
        if completed is not None:
            return self._finish(client, completed, thumbnail_path)
        raise PublishingError(
            "YouTube has not confirmed the upload.",
            platform="youtube",
            retryable=True,
            detail={"confirmed_bytes": confirmed, "size": size},
            hint="The upload will resume from the confirmed byte.",
            code="YOUTUBE_UPLOAD_INCOMPLETE",
            category="incomplete",
        )

    def _finish(
        self,
        client: httpx.Client,
        payload: dict[str, Any],
        thumbnail_path: Path | None,
    ) -> YouTubeUploadResult:
        video_id = str(payload.get("id") or "")
        if not video_id:
            raise PublishingError(
                "YouTube did not return a video id.",
                platform="youtube",
                retryable=False,
                uncertain=True,
                hint="Check YouTube Studio before retrying to avoid a duplicate upload.",
                code="YOUTUBE_INVALID_RESPONSE",
                category="invalid_response",
            )
        if thumbnail_path is not None:
            self._set_thumbnail(client, video_id, thumbnail_path)
        self._stage("DONE", "Published to YouTube")
        self._progress(1.0, "Published to YouTube")
        return YouTubeUploadResult(
            video_id=video_id,
            url=f"{YOUTUBE_WATCH_URL}{video_id}",
            resume={},
        )

    def _set_thumbnail(self, client: httpx.Client, video_id: str, thumbnail_path: Path) -> None:
        """Best effort: unverified channels are not allowed custom thumbnails."""
        try:
            if not thumbnail_path.exists() or not thumbnail_path.is_file():
                return
            data = thumbnail_path.read_bytes()
            if not data or len(data) > MAX_THUMBNAIL_BYTES:
                return
            suffix = thumbnail_path.suffix.lower()
            content_type = "image/png" if suffix == ".png" else "image/jpeg"
            response = client.post(
                YOUTUBE_THUMBNAIL_URL,
                params={"videoId": video_id, "uploadType": "media"},
                headers={**self._headers(), "Content-Type": content_type},
                content=data,
            )
            if response.status_code >= 400:
                logger.warning(
                    "YouTube thumbnail upload skipped (status=%s)", response.status_code
                )
        except Exception as exc:  # never fail a successful publish for a thumbnail
            logger.warning("YouTube thumbnail upload failed: %s", redact(exc))
