"""Platform-independent live stream and chat primitives."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Protocol


@dataclass
class StreamInfo:
    platform: str
    title: str
    hls_url: str
    audio_url: str | None = None
    thumbnail_url: str | None = None
    is_live: bool = True
    duration: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    chat_available: bool = False
    chat_kind: str | None = None
    chat_id: str | None = None
    preview_url: str | None = None
    preview_kind: str = "none"
    extra: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def input_urls(self) -> list[str]:
        return [self.hls_url, self.audio_url] if self.audio_url else [self.hls_url]

    @property
    def needs_transcode(self) -> bool:
        """MPEG-TS copy is only safe for H.264 video + AAC audio."""
        video = (self.video_codec or "").lower()
        audio = (self.audio_codec or "").lower()
        if video and "h264" not in video and "avc" not in video:
            return True
        if audio and "aac" not in audio and "mp4a" not in audio:
            return True
        return False


@dataclass
class ChatMessage:
    at: float
    author: str
    text: str
    kind: str = "message"  # message | reaction | system
    emojis: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


ChatCallback = Callable[[ChatMessage], None]
StatusCallback = Callable[[str, str | None], None]


class ChatSource(Protocol):
    """A background chat reader owned by a live runtime."""

    def start(self, on_message: ChatCallback, on_status: StatusCallback) -> None: ...

    def stop(self) -> None: ...

    def status(self) -> tuple[str, str | None]: ...


class PlatformAdapter(ABC):
    """Resolve a live URL to a directly consumable HLS stream and chat source."""

    platform: str = "unknown"

    @abstractmethod
    def matches(self, url: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def resolve(self, url: str, *, db: Any | None = None) -> StreamInfo:
        raise NotImplementedError

    def create_chat(
        self,
        info: StreamInfo,
        *,
        epoch: datetime,
        stop_event: threading.Event,
    ) -> ChatSource | None:
        return None
