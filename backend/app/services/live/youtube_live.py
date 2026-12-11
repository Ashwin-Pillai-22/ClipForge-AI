"""YouTube Live adapter and official Data API chat reader.

Video capture resolves the public HLS manifest with yt-dlp. Chat is read from
the official YouTube Data API using the already-connected YouTube OAuth account
(scope ``youtube.readonly``), so no API key or scraping is involved.

Quota note: ``liveChatMessages.list`` is a billed Data API call. The default
poll interval is deliberately conservative and configurable through
``LIVE_YOUTUBE_CHAT_POLL_SEC`` because the project quota is shared with every
other YouTube call this backend makes.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.logging import get_logger
from app.db.session import session_scope
from app.services.live.base import (
    ChatCallback,
    ChatSource,
    PlatformAdapter,
    StatusCallback,
    StreamInfo,
    ChatMessage,
)
from app.services.live.chat_pulse import extract_emojis
from app.services.live.resolve import (
    is_youtube_url,
    preview_for,
    resolve_ytdlp_stream,
    youtube_video_id,
)

logger = get_logger("services.live.youtube")

API_BASE = "https://www.googleapis.com/youtube/v3"
# The live chat listing method lives at ``liveChat/messages`` in YouTube's
# discovery document (``flatPath``). The older ``liveChatMessages`` alias is
# not routed by the API frontend and answers with an empty 404.
CHAT_MESSAGES_URL = f"{API_BASE}/liveChat/messages"
MAX_RESULTS = 200
# Access tokens last about an hour. Refresh a little early so a long stream
# does not have to hit a 401 before recovering.
TOKEN_REFRESH_SEC = 2700.0
SEEN_LIMIT = 6000


class YouTubeChatSource(ChatSource):
    def __init__(self, video_id: str, *, epoch: datetime, stop_event: threading.Event) -> None:
        self.video_id = video_id
        self.epoch = epoch
        self._stop = stop_event
        self._thread: threading.Thread | None = None
        self._status = "PENDING"
        self._error: str | None = None
        self._live_chat_id: str | None = None
        # YouTube returns recent history on every fresh page token. Remembering
        # message ids prevents duplicate counting and false spikes after a
        # reconnect.
        self._seen: set[str] = set()
        self._seen_order: list[str] = []
        # The first page returned by YouTube is backfill from before capture
        # began; it is recorded but never emitted.
        self._primed = False
        self._last_warning: dict[str, float] = {}

    def _warn(self, key: str, message: str, *args: Any) -> None:
        """Log repeated API faults at most once a minute."""
        now = time.monotonic()
        if now - self._last_warning.get(key, float("-inf")) < 60.0:
            return
        self._last_warning[key] = now
        logger.warning(message, *args)

    # -- public API ----------------------------------------------------

    def start(self, on_message: ChatCallback, on_status: StatusCallback) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            args=(on_message, on_status),
            name=f"live-chat-youtube-{self.video_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def status(self) -> tuple[str, str | None]:
        return self._status, self._error

    # -- internals -----------------------------------------------------

    def _set_status(self, on_status: StatusCallback, status: str, error: str | None = None) -> None:
        self._status = status
        self._error = error
        try:
            on_status(status, error)
        except Exception:  # pragma: no cover - callback safety
            logger.debug("Chat status callback failed", exc_info=True)

    def _token(self, *, force: bool = False) -> str:
        from app.services.publishing import accounts

        with session_scope() as db:
            account = accounts.get_account(db, "youtube")
            if account is None or not account.access_token_enc:
                raise RuntimeError(
                    "YouTube chat needs a connected YouTube account. Connect one in Settings, "
                    "or use manual clipping without chat."
                )
            return accounts.access_token_for(db, account, force_refresh=force)

    def _remember(self, message_id: str) -> bool:
        """Track a message id, returning False when it was already handled."""
        if not message_id:
            return True
        if message_id in self._seen:
            return False
        self._seen.add(message_id)
        self._seen_order.append(message_id)
        if len(self._seen_order) > SEEN_LIMIT:
            for old in self._seen_order[: SEEN_LIMIT // 2]:
                self._seen.discard(old)
            del self._seen_order[: SEEN_LIMIT // 2]
        return True

    def _resolve_chat_id(self, token: str) -> str | None:
        response = httpx.get(
            f"{API_BASE}/videos",
            params={"part": "liveStreamingDetails,snippet", "id": self.video_id},
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(20.0, connect=10.0),
        )
        if response.status_code == 401:
            raise RuntimeError("YouTube authorization expired. Reconnect the account in Settings.")
        if response.status_code != 200:
            raise RuntimeError(f"YouTube API returned HTTP {response.status_code} while reading the stream.")
        items = (response.json() or {}).get("items") or []
        if not items:
            return None
        details = items[0].get("liveStreamingDetails") or {}
        return details.get("activeLiveChatId")

    def _emit_item(
        self, item: dict[str, Any], epoch_ts: float, on_message: ChatCallback
    ) -> None:
        snippet = item.get("snippet") or {}
        details = item.get("authorDetails") or {}
        text = str(snippet.get("displayMessage") or "")
        at = self._seconds_since_epoch(str(snippet.get("publishedAt") or ""), epoch_ts)
        message = ChatMessage(
            at=at,
            author=str(details.get("displayName") or ""),
            text=text,
            kind="message",
            emojis=extract_emojis(text),
            raw={"id": item.get("id")},
        )
        try:
            on_message(message)
        except Exception:  # pragma: no cover - callback safety
            logger.debug("Chat message callback failed", exc_info=True)

    def _run(self, on_message: ChatCallback, on_status: StatusCallback) -> None:
        backoff = 2.0
        reconnects = 0
        while not self._stop.is_set():
            try:
                self._set_status(on_status, "CONNECTING")
                token = self._token()
                if not self._live_chat_id:
                    self._live_chat_id = self._resolve_chat_id(token)
                    if not self._live_chat_id:
                        self._set_status(
                            on_status,
                            "UNAVAILABLE",
                            "This stream has no active live chat. Manual clipping still works.",
                        )
                        return
                    self._set_status(on_status, "CONNECTED")
                    backoff = 2.0

                page_token: str | None = None
                token_at = time.monotonic()
                while not self._stop.is_set():
                    if time.monotonic() - token_at > TOKEN_REFRESH_SEC:
                        token = self._token(force=True)
                        token_at = time.monotonic()
                    params: dict[str, Any] = {
                        "part": "snippet,authorDetails",
                        "liveChatId": self._live_chat_id,
                        "maxResults": MAX_RESULTS,
                    }
                    if page_token:
                        params["pageToken"] = page_token
                    response = httpx.get(
                        CHAT_MESSAGES_URL,
                        params=params,
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=httpx.Timeout(20.0, connect=10.0),
                    )
                    if response.status_code == 403:
                        self._set_status(
                            on_status,
                            "UNAVAILABLE",
                            "YouTube chat is disabled, restricted or the API quota is exhausted. "
                            "Manual clipping still works.",
                        )
                        return
                    if response.status_code == 401:
                        raise RuntimeError(
                            "YouTube authorization expired. Reconnect the account in Settings."
                        )
                    if response.status_code == 404:
                        # The chat is gone (stream ended, chat disabled, or the
                        # chat id rotated). Re-resolve once, then stop honestly
                        # instead of reconnecting forever.
                        self._live_chat_id = None
                        if reconnects >= 1:
                            self._set_status(
                                on_status,
                                "UNAVAILABLE",
                                "This live chat is no longer available. Manual clipping still works.",
                            )
                            return
                        reconnects += 1
                        raise RuntimeError("YouTube live chat is no longer available.")
                    if response.status_code != 200:
                        raise RuntimeError(f"YouTube chat API returned HTTP {response.status_code}.")
                    payload = response.json() or {}
                    reconnects = 0
                    epoch_ts = self.epoch.timestamp()
                    items = payload.get("items") or []
                    # YouTube returns recent history on the first page. Skip
                    # messages published before capture started, but emit the
                    # ones that arrived after it: dropping the whole first page
                    # made a quiet stream look like it had no chat at all.
                    for item in items:
                        if not self._remember(str(item.get("id") or "")):
                            continue
                        if not self._primed:
                            published = str((item.get("snippet") or {}).get("publishedAt") or "")
                            if self._seconds_since_epoch(published, epoch_ts) <= 0.0:
                                continue
                        self._emit_item(item, epoch_ts, on_message)
                        if self._status != "RECEIVING":
                            self._set_status(on_status, "RECEIVING")
                    self._primed = True
                    page_token = payload.get("nextPageToken") or None
                    interval = max(
                        float(settings.live_youtube_chat_poll_sec),
                        min(5.0, float(payload.get("pollingIntervalMillis") or 0) / 1000.0),
                    )
                    if self._stop.wait(interval):
                        return
            except Exception as exc:
                if self._stop.is_set():
                    return
                self._set_status(on_status, "RECONNECTING", str(exc)[:400])
                self._warn("reconnect", "YouTube chat reconnect in %.1fs: %s", backoff, exc)
                if self._stop.wait(backoff):
                    return
                backoff = min(settings.live_reconnect_max_delay_sec, backoff * 2)

    @staticmethod
    def _seconds_since_epoch(published: str, epoch_ts: float) -> float:
        if not published:
            return max(0.0, datetime.now(timezone.utc).timestamp() - epoch_ts)
        try:
            parsed = datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            return max(0.0, datetime.now(timezone.utc).timestamp() - epoch_ts)
        return max(0.0, parsed.timestamp() - epoch_ts)


class YouTubeLiveAdapter(PlatformAdapter):
    platform = "youtube"

    def matches(self, url: str) -> bool:
        return is_youtube_url(url)

    def resolve(self, url: str, *, db: Any | None = None) -> StreamInfo:
        info = resolve_ytdlp_stream(url, self.platform)
        video_id = youtube_video_id(url) or (info.extra or {}).get("id")
        info.chat_id = str(video_id) if video_id else None
        info.chat_kind = "youtube_data_api"
        info.chat_available = bool(info.chat_id)
        info.preview_url, info.preview_kind = preview_for(self.platform, info, url)
        if not info.chat_available:
            info.warnings.append(
                "No YouTube video id was found, so live chat is unavailable. Manual clipping still works."
            )
        return info

    def create_chat(
        self,
        info: StreamInfo,
        *,
        epoch: datetime,
        stop_event: threading.Event,
    ) -> ChatSource | None:
        if not info.chat_id:
            return None
        return YouTubeChatSource(info.chat_id, epoch=epoch, stop_event=stop_event)
