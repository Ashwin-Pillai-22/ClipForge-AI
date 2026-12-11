"""Instagram Reels publishing through the official Instagram API.

Flow: create a REELS container that references a public HTTPS video URL, poll
until Meta finishes processing, then call ``media_publish``. The rendered file
is never uploaded from disk here; Meta downloads it from the signed URL.

``media_publish`` is the one call where a lost response could hide a successful
post. Before every publish attempt the caller persists ``publish_requested``;
on retry this module checks recent media first and refuses to publish twice when
the outcome is ambiguous.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.core.exceptions import CancelledError
from app.core.logging import get_logger
from app.schemas.publishing import InstagramMetadata
from app.services.publishing.errors import PublishingError, TokenExpiredError, redact
from app.services.publishing.mapping import build_instagram_container_payload

logger = get_logger("services.publishing.instagram")

GRAPH_BASE = "https://graph.instagram.com"
TERMINAL_FAILURES = {"ERROR", "EXPIRED"}

ProgressCallback = Callable[[float, str], None]
ResumeCallback = Callable[[dict[str, Any]], None]


@dataclass
class InstagramResult:
    media_id: str
    url: str
    resume: dict[str, Any] = field(default_factory=dict)


def _parse_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("+0000"):
        text = text[:-5] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _instagram_error(
    response: httpx.Response, fallback: str, *, uncertain: bool = False
) -> PublishingError:
    message = fallback
    detail: dict[str, Any] = {"status": response.status_code}
    code: Any = None
    subcode: Any = None
    transient = False
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("error_user_msg") or error.get("message") or fallback)
            code = error.get("code")
            subcode = error.get("error_subcode")
            transient = bool(error.get("is_transient"))
            detail.update(
                {
                    "type": error.get("type"),
                    "code": code,
                    "error_subcode": subcode,
                    "error_user_title": error.get("error_user_title"),
                    "fbtrace_id": error.get("fbtrace_id"),
                }
            )

    retryable = response.status_code >= 500 or response.status_code == 429 or transient
    hint = "Try again. ClipForge keeps the same container where possible."
    error_code = "INSTAGRAM_PUBLISH_FAILED"

    if response.status_code == 401 or code == 190:
        return TokenExpiredError("instagram")
    if code in {4, 17, 32, 613} or subcode in {2207042}:
        retryable = True
        error_code = "INSTAGRAM_RATE_LIMITED"
        hint = "Instagram is rate limiting this account. ClipForge will retry with backoff."
    elif code in {9007, 2207027}:
        retryable = True
        error_code = "INSTAGRAM_PROCESSING"
        hint = "Instagram is still processing the video. ClipForge will retry."
    elif code == 2207020 or subcode == 2207020:
        retryable = True
        error_code = "INSTAGRAM_CONTAINER_EXPIRED"
        hint = "The upload container expired. ClipForge will create a fresh one."
    elif code == 2207026 or subcode == 2207026:
        retryable = False
        error_code = "INSTAGRAM_UNSUPPORTED_MEDIA"
        hint = "Use an MP4 with H.264 (or HEVC) video and AAC audio, then try again."
    elif code == 36003 or subcode == 36003:
        retryable = False
        error_code = "INSTAGRAM_ASPECT_RATIO"
        hint = "Reels must be 9:16. Render this clip in 9:16 and publish again."
    elif response.status_code == 400:
        retryable = False
        error_code = "INSTAGRAM_INVALID_REQUEST"
        hint = "Check the caption, media URL and account type, then try again."
    elif response.status_code == 403:
        retryable = False
        error_code = "INSTAGRAM_FORBIDDEN"
        hint = "Reconnect the Instagram account and confirm it is a Creator or Business account."

    return PublishingError(
        message,
        platform="instagram",
        retryable=retryable,
        detail=detail,
        hint=hint,
        code=error_code,
        uncertain=uncertain,
    )


class InstagramPublisher:
    def __init__(
        self,
        access_token: str,
        user_id: str,
        *,
        on_progress: ProgressCallback | None = None,
        on_resume: ResumeCallback | None = None,
        cancel_event=None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self._token = access_token
        self._user_id = user_id
        self._on_progress = on_progress
        self._on_resume = on_resume
        self._cancel_event = cancel_event
        self._sleep = sleep_fn

    # -- helpers ---------------------------------------------------------

    def _progress(self, value: float, message: str) -> None:
        if self._on_progress is not None:
            self._on_progress(max(0.0, min(1.0, value)), message)

    def _persist_resume(self, resume: dict[str, Any]) -> None:
        if self._on_resume is not None:
            self._on_resume(dict(resume))

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0, read=60.0, write=60.0))

    def _url(self, path: str) -> str:
        return f"{GRAPH_BASE}/{settings.instagram_graph_version}/{path}"

    def _check_cancel(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise CancelledError("Publishing was cancelled.", code="PUBLISH_CANCELLED")

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            with self._client() as client:
                return client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise PublishingError(
                "Could not reach Instagram.",
                platform="instagram",
                retryable=True,
                detail=redact(exc),
                hint="Check the network connection and try again.",
                code="INSTAGRAM_NETWORK_ERROR",
            ) from exc

    # -- API calls -------------------------------------------------------

    def create_container(self, media_url: str, metadata: InstagramMetadata) -> str:
        parsed = urlparse(media_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise PublishingError(
                "Instagram requires a public HTTPS video URL.",
                platform="instagram",
                retryable=False,
                hint="Set PUBLIC_BASE_URL to a public HTTPS origin and try again.",
                code="PUBLIC_BASE_URL_REQUIRED",
            )
        if parsed.hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
            raise PublishingError(
                "Instagram cannot download from localhost.",
                platform="instagram",
                retryable=False,
                hint="Expose the backend through an HTTPS tunnel or deploy it, then retry.",
                code="PUBLIC_BASE_URL_REQUIRED",
            )

        self._progress(0.35, "Creating Instagram container")
        response = self._request(
            "POST",
            self._url(f"{self._user_id}/media"),
            data=build_instagram_container_payload(metadata, media_url),
            params={"access_token": self._token},
        )
        if response.status_code == 401:
            raise TokenExpiredError("instagram")
        if response.status_code >= 400:
            raise _instagram_error(response, "Instagram rejected the Reels container.")
        container_id = str((response.json() or {}).get("id") or "")
        if not container_id:
            raise PublishingError(
                "Instagram did not return a container id.",
                platform="instagram",
                retryable=True,
                code="INSTAGRAM_INVALID_RESPONSE",
            )
        return container_id

    def fetch_status(self, container_id: str) -> dict[str, Any]:
        response = self._request(
            "GET",
            self._url(container_id),
            params={"fields": "status_code,status", "access_token": self._token},
        )
        if response.status_code == 401:
            raise TokenExpiredError("instagram")
        if response.status_code >= 400:
            raise _instagram_error(response, "Could not read the Instagram container status.")
        payload = response.json() or {}
        return payload if isinstance(payload, dict) else {}

    def wait_for_container(self, container_id: str) -> dict[str, Any]:
        started = time.monotonic()
        timeout = settings.instagram_poll_timeout_sec
        interval = max(1.0, settings.instagram_poll_interval_sec)
        last: dict[str, Any] = {}
        while True:
            self._check_cancel()
            last = self.fetch_status(container_id)
            status = str(last.get("status_code") or "").upper()
            if status == "FINISHED":
                self._progress(0.85, "Instagram finished processing")
                return last
            if status == "ERROR":
                raise PublishingError(
                    "Instagram could not process this video.",
                    platform="instagram",
                    retryable=False,
                    detail=last,
                    hint="Check the Reels format requirements (9:16, H.264, AAC) and render again.",
                    code="INSTAGRAM_PROCESSING_FAILED",
                )
            if status == "EXPIRED":
                raise PublishingError(
                    "The Instagram container expired before publishing.",
                    platform="instagram",
                    retryable=True,
                    hint="ClipForge will create a new container on the next attempt.",
                    code="INSTAGRAM_CONTAINER_EXPIRED",
                )
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                raise PublishingError(
                    "Instagram took too long to process the video.",
                    platform="instagram",
                    retryable=True,
                    detail={"status": status, "elapsed_sec": int(elapsed)},
                    hint="ClipForge will retry and keep the same container if it is still valid.",
                    code="INSTAGRAM_PROCESSING_TIMEOUT",
                )
            ratio = min(0.8, 0.45 + (elapsed / timeout) * 0.35)
            self._progress(ratio, "Instagram is processing the video")
            self._sleep(interval)

    def publish_container(self, container_id: str) -> str:
        response = self._request(
            "POST",
            self._url(f"{self._user_id}/media_publish"),
            data={"creation_id": container_id},
            params={"access_token": self._token},
        )
        if response.status_code == 401:
            raise TokenExpiredError("instagram")
        if response.status_code >= 400:
            # A 5xx can mean Meta accepted the publish but failed to answer.
            raise _instagram_error(
                response,
                "Instagram rejected the publish request.",
                uncertain=response.status_code >= 500,
            )
        media_id = str((response.json() or {}).get("id") or "")
        if not media_id:
            raise PublishingError(
                "Instagram did not return a media id.",
                platform="instagram",
                retryable=False,
                detail="The post may exist. Check Instagram before publishing again.",
                hint="Open Instagram to confirm, then use Retry only if the post is missing.",
                code="INSTAGRAM_PUBLISH_UNCERTAIN",
                uncertain=True,
            )
        return media_id

    def fetch_permalink(self, media_id: str) -> str:
        try:
            response = self._request(
                "GET",
                self._url(media_id),
                params={"fields": "permalink", "access_token": self._token},
            )
            if response.status_code >= 400:
                return ""
            return str((response.json() or {}).get("permalink") or "")
        except PublishingError:
            return ""

    def recent_media(self) -> list[dict[str, Any]]:
        response = self._request(
            "GET",
            self._url(f"{self._user_id}/media"),
            params={"fields": "id,permalink,timestamp", "limit": 10, "access_token": self._token},
        )
        if response.status_code == 401:
            raise TokenExpiredError("instagram")
        if response.status_code >= 400:
            raise _instagram_error(response, "Could not list recent Instagram media.")
        payload = response.json() or {}
        data = payload.get("data") if isinstance(payload, dict) else None
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    # -- orchestration ---------------------------------------------------

    def _find_published_media(self, resume: dict[str, Any]) -> dict[str, Any] | None:
        """Look for a post created after the ambiguous publish request."""
        since = _parse_timestamp(resume.get("publish_requested_at"))
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(minutes=15)
        since = since - timedelta(seconds=120)
        known = {str(item) for item in (resume.get("known_media_ids") or [])}
        # Give Meta a moment to expose a post that was just accepted.
        for attempt in range(3):
            self._check_cancel()
            items = self.recent_media()
            matches = []
            for item in items:
                media_id = str(item.get("id") or "")
                if not media_id:
                    continue
                if known:
                    if media_id not in known:
                        matches.append(item)
                elif (_parse_timestamp(item.get("timestamp")) or since) >= since:
                    matches.append(item)
            if matches:
                matches.sort(key=lambda item: _parse_timestamp(item.get("timestamp")) or since, reverse=True)
                return matches[0]
            if attempt < 2:
                self._sleep(2.0)
        return None

    def publish(
        self,
        media_url: str,
        metadata: InstagramMetadata,
        *,
        resume: dict[str, Any] | None = None,
    ) -> InstagramResult:
        resume = dict(resume or {})
        container_id = str(resume.get("container_id") or "")
        publish_requested = bool(resume.get("publish_requested"))

        if container_id and publish_requested:
            self._progress(0.2, "Checking an interrupted Instagram publish")
            existing = self._find_published_media(resume)
            if existing is not None:
                media_id = str(existing.get("id") or "")
                self._progress(1.0, "Published to Instagram")
                return InstagramResult(
                    media_id=media_id,
                    url=str(existing.get("permalink") or ""),
                    resume={},
                )
            status = str(self.fetch_status(container_id).get("status_code") or "").upper()
            if status in TERMINAL_FAILURES:
                # The container is unusable and no post exists, so a fresh
                # container is safe.
                container_id = ""
                resume = {}
            else:
                # No matching post and the container is still valid: the
                # publish request never reached Meta, so it is safe to retry.
                resume["publish_requested"] = False

        if not container_id:
            container_id = self.create_container(media_url, metadata)
            resume = {"container_id": container_id}
            self._persist_resume(resume)

        self.wait_for_container(container_id)

        self._check_cancel()
        # Record existing posts so an ambiguous retry can distinguish a new
        # post from unrelated recent activity.
        try:
            known_ids = [str(item.get("id")) for item in self.recent_media() if item.get("id")]
        except PublishingError:
            known_ids = []
        resume["known_media_ids"] = known_ids
        resume["publish_requested"] = True
        resume["publish_requested_at"] = datetime.now(timezone.utc).isoformat()
        # Persist before the call so a lost response can be resolved later
        # without creating a duplicate post.
        self._persist_resume(resume)
        self._progress(0.9, "Publishing to Instagram")

        try:
            media_id = self.publish_container(container_id)
        except PublishingError as exc:
            if not getattr(exc, "uncertain", False):
                resume["publish_requested"] = False
                self._persist_resume(resume)
            raise

        permalink = self.fetch_permalink(media_id)
        self._progress(1.0, "Published to Instagram")
        return InstagramResult(media_id=media_id, url=permalink, resume={})
