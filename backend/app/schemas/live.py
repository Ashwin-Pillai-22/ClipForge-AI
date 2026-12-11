"""Pydantic schemas for live stream monitoring and live clips."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

LivePlatform = Literal["youtube", "twitch", "hls"]
LiveSessionStatus = Literal[
    "CONNECTING",
    "CONNECTED",
    "PAUSED",
    "RECONNECTING",
    "STOPPED",
    "DISCONNECTED",
    "FAILED",
]
LiveChatStatus = Literal[
    "PENDING", "CONNECTING", "CONNECTED", "RECEIVING", "UNAVAILABLE", "RECONNECTING", "ERROR", "STOPPED"
]
LiveClipStatus = Literal["PROCESSING", "READY", "FAILED"]
LiveClipProcessingStatus = Literal["QUEUED", "ANALYZING", "TRANSCRIBING", "COMPLETED", "FAILED"]
LiveMomentStatus = Literal[
    "DETECTED", "PENDING", "PROCESSING", "CLIPPED", "SKIPPED", "DUPLICATE", "FAILED"
]


class LiveConfig(BaseModel):
    """Per-session detection and capture settings."""

    auto_clip: bool = True
    pre_event_sec: float = Field(default=40.0, ge=5, le=120)
    post_event_sec: float = Field(default=10.0, ge=2, le=60)
    min_viral_score: float = Field(default=65.0, ge=1, le=100)
    sensitivity: float = Field(default=0.5, ge=0, le=1)
    sensitivity_level: Literal["low", "balanced", "high"] = "balanced"
    segment_sec: float = Field(default=3.0, ge=2, le=4)
    buffer_seconds: float = Field(default=120.0, ge=30, le=600)
    cooldown_sec: float = Field(default=25.0, ge=0, le=300)
    merge_sec: float = Field(default=8.0, ge=0, le=120)


class LiveSessionCreate(BaseModel):
    url: str = Field(min_length=4, max_length=2000)
    platform: LivePlatform | None = None
    config: LiveConfig | None = None


class LiveSessionUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    config: LiveConfig | None = None


class LiveSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    url: str
    platform: str
    title: str
    stream_title: str
    thumbnail_url: str | None = None
    preview_url: str | None = None
    status: LiveSessionStatus | str
    chat_status: LiveChatStatus | str
    chat_error: str | None = None
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    config_json: dict[str, Any] = Field(default_factory=dict)
    stats_json: dict[str, Any] = Field(default_factory=dict)
    duration: float = 0.0
    started_at: datetime | None = None
    ended_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    active: bool = False
    preview_kind: Literal["iframe", "video", "none"] = "none"
    chat_available: bool = False
    chat_note: str | None = None


class LiveSessionListOut(BaseModel):
    items: list[LiveSessionOut]
    total: int


class LiveChatPoint(BaseModel):
    at: float
    messages: int
    score: float = 0.0


class LiveEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    session_id: str
    at: float
    author: str
    message: str
    kind: str
    emojis_json: list[str] = Field(default_factory=list)
    score: float = 0.0
    created_at: datetime


class LiveMomentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    session_id: str
    at: float
    window_start: float
    window_end: float
    score: float
    potential: Literal["high", "medium", "low"] | None = None
    signals_json: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None
    error: str | None = None
    keywords_json: list[str] = Field(default_factory=list)
    message_count: int = 0
    participant_count: int = 0
    status: LiveMomentStatus | str
    live_clip_id: str | None = None
    created_at: datetime


class LiveClipOut(BaseModel):
    id: str
    session_id: str
    project_id: str
    clip_id: str
    title: str
    platform: str
    stream_title: str
    source_url: str
    mode: str
    start_offset: float
    end_offset: float
    duration: float
    viral_score: float
    potential: Literal["high", "medium", "low"] | None = None
    reason: str | None = None
    signals_json: dict[str, Any] = Field(default_factory=dict)
    status: LiveClipStatus | str
    processing_status: LiveClipProcessingStatus | str
    processing_error: str | None = None
    thumbnail_url: str | None = None
    video_url: str | None = None
    download_url: str
    rendered_video_url: str | None = None
    clip_status: str | None = None
    render_status: str | None = None
    render_error: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    editing_status: str = "Waiting for editing"
    editing_preset: str | None = None
    publish_url: str | None = None
    publish_error: str | None = None
    created_at: datetime
    updated_at: datetime


class LiveClipListOut(BaseModel):
    items: list[LiveClipOut]
    total: int


class LiveClipUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class ManualClipRequest(BaseModel):
    duration_sec: float | None = Field(default=None, ge=5, le=600)
    # Optional explicit end position in stream seconds. Manual clips normally
    # end at the newest complete segment.
    end_offset: float | None = Field(default=None, ge=0)


class ClipMomentRequest(BaseModel):
    pre_event_sec: float | None = Field(default=None, ge=0, le=120)
    post_event_sec: float | None = Field(default=None, ge=0, le=60)


class LiveDashboardOut(BaseModel):
    session: LiveSessionOut
    chat_series: list[LiveChatPoint] = Field(default_factory=list)
    recent_events: list[LiveEventOut] = Field(default_factory=list)
    moments: list[LiveMomentOut] = Field(default_factory=list)
    clips: list[LiveClipOut] = Field(default_factory=list)


class LivePlatformInfo(BaseModel):
    id: LivePlatform
    label: str
    available: bool
    chat_available: bool
    requires_credentials: bool
    note: str


class LivePlatformsOut(BaseModel):
    items: list[LivePlatformInfo]
    ffmpeg: bool
    ffprobe: bool
    youtube_connected: bool
    twitch_chat: bool
    hls_supported: bool
    max_sessions: int
    notes: list[str] = Field(default_factory=list)
