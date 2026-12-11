"""Auto process & publish schemas.

The config is intentionally grouped the same way the UI panel is: captions,
rendering, one block per platform, then publishing preferences. Everything is
validated here so the durable run can be replayed without the frontend.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.accounts import SocialPlatform
from app.schemas.publishing import (
    InstagramMetadata,
    YouTubeMetadata,
    YouTubePrivacy,
)

AutoProcessStatus = Literal[
    "QUEUED",
    "ANALYZING",
    "PROCESSING",
    "WAITING_APPROVAL",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]
AutoProcessClipStatus = Literal[
    "PENDING",
    "RENDERING",
    "METADATA",
    "VALIDATION",
    "WAITING_APPROVAL",
    "PUBLISHING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]
ChannelStatus = Literal[
    "PENDING",
    "READY",
    "RUNNING",
    "SAVED",
    "PUBLISHED",
    "FAILED",
    "SKIPPED",
    "DISABLED",
]
CaptionAnimationStyle = Literal[
    "word_highlight",
    "karaoke",
    "pop_up",
    "static",
    "dynamic_emphasis",
]
CaptionBackground = Literal["none", "solid", "semi"]
CaptionPosition = Literal["top", "lower_middle", "middle", "bottom"]
EditingPreset = Literal["viral_shorts", "gaming", "podcast", "minimal", "custom"]
UploadDestination = Literal["shorts", "regular"]
OutputResolution = Literal["720p", "1080p"]
PublishMode = Literal["save_only", "publish"]

_HEX = r"^#[0-9A-Fa-f]{6}$"


class CaptionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    preset: Literal["modern_podcast", "minimal", "bold_viral", "cinematic"] = "modern_podcast"
    animation: CaptionAnimationStyle = "word_highlight"
    font: str = Field(default="Arial", max_length=80)
    size: int = Field(default=62, ge=24, le=140)
    text_color: str = Field(default="#FFFFFF", pattern=_HEX)
    highlight_color: str = Field(default="#8B5CF6", pattern=_HEX)
    position: CaptionPosition = "bottom"
    background: CaptionBackground = "none"
    background_color: str = Field(default="#000000", pattern=_HEX)
    outline: bool = True
    outline_color: str = Field(default="#000000", pattern=_HEX)
    outline_width: float = Field(default=4.0, ge=0, le=14)
    shadow: bool = True
    uppercase: bool = False

    @field_validator("font")
    @classmethod
    def _clean_font(cls, value: str) -> str:
        return " ".join(str(value or "").split()) or "Arial"


class RenderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: OutputResolution = "1080p"
    # ``None`` keeps the aspect ratio chosen while clipping. Setting a value
    # overrides it explicitly, which the UI warns about.
    aspect_ratio: Literal["9:16", "1:1", "16:9"] | None = None
    video_format: Literal["mp4"] = "mp4"
    # CRF quality: lower is better. 18 matches the deployment default.
    quality: int = Field(default=18, ge=12, le=32)
    music_track: str | None = Field(default=None, max_length=160)
    music_volume: float = Field(default=0.12, ge=0, le=1)
    burn_captions: bool = True
    # Smart enhancement. ``remove_dead_air`` only trims silent gaps that are
    # longer than the threshold; speech and its natural pauses are preserved.
    remove_dead_air: bool = False
    dead_air_threshold_sec: float = Field(default=0.85, ge=0.3, le=4.0)
    # Facecam is only laid out when detection actually finds a face region.
    facecam_enabled: bool = True
    facecam_layout: Literal[
        "auto", "gameplay_facecam", "gameplay_only", "facecam_only", "off"
    ] = "auto"
    facecam_position: Literal[
        "auto", "top-left", "top-right", "bottom-left", "bottom-right", "custom"
    ] = "auto"
    zoom: bool = False
    zoom_amount: float = Field(default=0.04, ge=0, le=0.2)
    normalize_audio: bool = True


class YouTubeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    account_id: str | None = None
    # Optional overrides. Empty strings fall back to AI-generated metadata.
    title: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=5000)
    tags: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    visibility: YouTubePrivacy = "private"
    made_for_kids: bool = False
    category_id: str = "22"
    use_custom_thumbnail: bool = True
    # Shorts and regular videos use different metadata conventions. The
    # rendering aspect ratio remains the explicit source of truth.
    destination: UploadDestination = "shorts"
    auto_metadata: bool = True


class InstagramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    account_id: str | None = None
    caption: str = Field(default="", max_length=2200)
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    share_to_feed: bool = True


class PublishingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Save-only is the safe default: render + metadata, no upload.
    mode: PublishMode = "save_only"
    require_approval: bool = True
    # Required before a public YouTube upload can be queued.
    confirm_public: bool = False


class AutoProcessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caption: CaptionConfig = Field(default_factory=CaptionConfig)
    render: RenderConfig = Field(default_factory=RenderConfig)
    youtube: YouTubeConfig = Field(default_factory=YouTubeConfig)
    instagram: InstagramConfig = Field(default_factory=InstagramConfig)
    publishing: PublishingConfig = Field(default_factory=PublishingConfig)
    # Empty means "pick the top clips". A list keeps the user's order.
    clip_ids: list[str] = Field(default_factory=list)
    max_clips: int = Field(default=5, ge=1, le=20)
    # ``custom`` preserves a config edited directly in the panel. Presets are
    # applied when global defaults are loaded, not on every replay.
    editing_preset: EditingPreset = "custom"


class AutoProcessRequest(BaseModel):
    config: AutoProcessConfig = Field(default_factory=AutoProcessConfig)


class AutoProcessMetadataUpdate(BaseModel):
    """Editable per-platform metadata before publishing."""

    youtube: YouTubeMetadata | None = None
    instagram: InstagramMetadata | None = None


class PublishClipRequest(BaseModel):
    platforms: list[SocialPlatform] = Field(min_length=1, max_length=2)
    confirm_public: bool = False

    @field_validator("platforms")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("Each platform can only be selected once")
        return value


class AutoProcessClipOut(BaseModel):
    id: str
    run_id: str
    clip_id: str
    position: int
    clip_title: str
    clip_duration: float = 0.0
    clip_thumbnail_url: str | None = None
    clip_video_url: str | None = None
    status: AutoProcessClipStatus
    stage: str = ""
    progress: float = 0.0
    message: str = ""
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    caption_status: ChannelStatus
    render_status: ChannelStatus
    metadata_status: ChannelStatus
    youtube_status: ChannelStatus
    instagram_status: ChannelStatus
    render_job_id: str | None = None
    youtube_job_id: str | None = None
    instagram_job_id: str | None = None
    youtube_metadata: dict[str, Any] = Field(default_factory=dict)
    instagram_metadata: dict[str, Any] = Field(default_factory=dict)
    render_settings: dict[str, Any] = Field(default_factory=dict)
    attempts: int = 0
    can_retry: bool = False
    can_rerender: bool = False
    can_edit_metadata: bool = False
    can_publish: bool = False
    can_approve: bool = False
    approved_at: datetime | None = None
    published_at: datetime | None = None
    finished_at: datetime | None = None


class AutoProcessRunOut(BaseModel):
    id: str
    project_id: str
    project_title: str
    status: AutoProcessStatus
    stage: str = ""
    progress: float = 0.0
    message: str = ""
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)
    total_clips: int = 0
    completed_clips: int = 0
    failed_clips: int = 0
    cancel_requested: bool = False
    clips: list[AutoProcessClipOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AutoProcessRunListOut(BaseModel):
    items: list[AutoProcessRunOut]
    total: int
