"""Twitch Live adapter and anonymous read-only IRC chat reader.

Twitch exposes public live HLS through yt-dlp. Chat is read over the official
Twitch IRC interface using an anonymous ``justinfan`` login: no credentials are
stored, no write actions are possible, and the connection is read-only.
"""

from __future__ import annotations

import random
import re
import socket
import threading
import time
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.services.live.base import (
    ChatCallback,
    ChatMessage,
    ChatSource,
    PlatformAdapter,
    StatusCallback,
    StreamInfo,
)
from app.services.live.chat_pulse import extract_emojis
from app.services.live.resolve import (
    is_twitch_url,
    preview_for,
    resolve_ytdlp_stream,
    twitch_channel,
)

logger = get_logger("services.live.twitch")

IRC_HOST = "irc.chat.twitch.tv"
IRC_PORT = 6667
_TAG_RE = re.compile(r"([^=;]+)=([^;]*)")
_PRIVMSG_RE = re.compile(r"^:([^!]+)![^ ]+ PRIVMSG #[^ ]+ :(.*)$")


def _parse_tags(raw: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for key, value in _TAG_RE.findall(raw):
        tags[key] = value
    return tags


def _emote_count(raw: str) -> int:
    if not raw:
        return 0
    total = 0
    for part in raw.split("/"):
        _, _, positions = part.partition(":")
        if positions:
            total += len(positions.split(","))
    return total


class TwitchChatSource(ChatSource):
    def __init__(self, channel: str, *, epoch: datetime, stop_event: threading.Event) -> None:
        self.channel = channel.lower()
        self.epoch = epoch
        self._stop = stop_event
        self._thread: threading.Thread | None = None
        self._status = "PENDING"
        self._error: str | None = None
        self._last_warning: dict[str, float] = {}

    def _warn(self, key: str, message: str, *args: Any) -> None:
        """Log repeated connection faults at most once a minute."""
        now = time.monotonic()
        if now - self._last_warning.get(key, float("-inf")) < 60.0:
            return
        self._last_warning[key] = now
        logger.warning(message, *args)

    def start(self, on_message: ChatCallback, on_status: StatusCallback) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            args=(on_message, on_status),
            name=f"live-chat-twitch-{self.channel}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def status(self) -> tuple[str, str | None]:
        return self._status, self._error

    def _set_status(self, on_status: StatusCallback, status: str, error: str | None = None) -> None:
        self._status = status
        self._error = error
        try:
            on_status(status, error)
        except Exception:  # pragma: no cover
            logger.debug("Chat status callback failed", exc_info=True)

    def _run(self, on_message: ChatCallback, on_status: StatusCallback) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            sock: socket.socket | None = None
            try:
                self._set_status(on_status, "CONNECTING")
                sock = socket.create_connection((IRC_HOST, IRC_PORT), timeout=15)
                sock.settimeout(1.0)
                nick = f"justinfan{random.randint(10000, 99999)}"
                self._send(sock, "CAP REQ :twitch.tv/tags twitch.tv/commands")
                self._send(sock, "PASS SCHMOOPIIE")
                self._send(sock, f"NICK {nick}")
                self._send(sock, f"JOIN #{self.channel}")
                self._set_status(on_status, "CONNECTED")
                backoff = 2.0
                buffer = ""
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(8192)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise ConnectionError("Twitch IRC closed the connection.")
                    buffer += chunk.decode("utf-8", errors="replace")
                    while "\r\n" in buffer:
                        line, buffer = buffer.split("\r\n", 1)
                        # Twitch sends PING roughly every five minutes and drops
                        # connections that never answer. Without PONG, chat dies
                        # silently while the session still looks connected.
                        if line.startswith("PING"):
                            self._send(sock, f"PONG {line[4:].strip() or ':tmi.twitch.tv'}")
                            continue
                        self._handle_line(line, on_message, on_status)
            except Exception as exc:
                if self._stop.is_set():
                    return
                self._set_status(on_status, "RECONNECTING", str(exc)[:400])
                self._warn("reconnect", "Twitch chat reconnect in %.1fs: %s", backoff, exc)
                if self._stop.wait(backoff):
                    return
                backoff = min(30.0, backoff * 2)
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    @staticmethod
    def _send(sock: socket.socket, line: str) -> None:
        sock.sendall(f"{line}\r\n".encode("utf-8"))

    def _handle_line(
        self, line: str, on_message: ChatCallback, on_status: StatusCallback
    ) -> None:
        # Tags are negotiated with CAP REQ, but if the server (or a proxy) does
        # not honour it, PRIVMSG still arrives untagged. Accept both forms so a
        # failed capability negotiation cannot silently drop every message.
        tags_raw = ""
        if line.startswith("@"):
            tags_raw, _, line = line.partition(" ")
        match = _PRIVMSG_RE.match(line)
        if not match:
            return
        tags = _parse_tags(tags_raw[1:]) if tags_raw else {}
        author, text = match.groups()
        emote_raw = tags.get("emotes", "")
        emojis = extract_emojis(text)
        emote_total = _emote_count(emote_raw)
        if emote_total:
            emojis.extend(["emote"] * emote_total)
        at = max(0.0, datetime.now().timestamp() - self.epoch.timestamp())
        message = ChatMessage(
            at=at,
            author=tags.get("display-name") or author,
            text=text,
            kind="message",
            emojis=emojis,
            raw={"id": tags.get("id"), "emotes": emote_raw, "bits": tags.get("bits")},
        )
        try:
            on_message(message)
        except Exception:  # pragma: no cover
            logger.debug("Chat message callback failed", exc_info=True)
        if self._status != "RECEIVING":
            self._set_status(on_status, "RECEIVING")


class TwitchLiveAdapter(PlatformAdapter):
    platform = "twitch"

    def matches(self, url: str) -> bool:
        return is_twitch_url(url)

    def resolve(self, url: str, *, db: Any | None = None) -> StreamInfo:
        info = resolve_ytdlp_stream(url, self.platform)
        channel = twitch_channel(url) or (info.extra or {}).get("channel")
        info.chat_id = str(channel) if channel else None
        info.chat_kind = "twitch_irc"
        info.chat_available = bool(info.chat_id)
        info.preview_url, info.preview_kind = preview_for(self.platform, info, url)
        if not info.chat_available:
            info.warnings.append(
                "No Twitch channel was found, so live chat is unavailable. Manual clipping still works."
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
        return TwitchChatSource(info.chat_id, epoch=epoch, stop_event=stop_event)
