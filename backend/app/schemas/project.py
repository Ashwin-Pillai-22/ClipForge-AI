"""Pydantic API schemas — projects and settings."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.facecam import FacecamCustomPosition, FacecamRegion
from app.schemas.mood import MoodId

AspectRatio = Literal["9:16", "16:9", "1:1"]
MoodMode = Literal["auto", "manual", "off"]


class RenderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caption_preset: Literal["modern_podcast", "minimal", "bold_viral", "cinematic"] = "modern_podcast"
    caption_font: str = Field(default="Arial", max_length=80)
    caption_size: int = Field(default=62, ge=24, le=140)
    caption_position: Literal["top", "lower_middle", "middle", "bottom"] = "bottom"
    caption_margin_v: int = Field(default=260, ge=0, le=900)
    highlight_color: str = Field(default="#8B5CF6", pattern=r"^#[0-9A-Fa-f]{6}$")
    text_color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str = Field(default="#000000", pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_width: float = Field(default=4.0, ge=0, le=14)
    # Optional caption box behind the text. ``none`` preserves the historical
    # look; ``solid`` and ``semi`` use ASS BorderStyle 4 with an opaque or
    # half-transparent BackColour.
    caption_background: Literal["none", "solid", "semi"] = "none"
    caption_background_color: str = Field(default="#000000", pattern=r"^#[0-9A-Fa-f]{6}$")
    caption_shadow: bool = True
    uppercase: bool = False
    word_pop: bool = True

    # Animated, mood-aware captions ---------------------------------------
    captions_enabled: bool = True
    mood_mode: MoodMode = "auto"
    mood_styling: bool = True
    caption_mood: MoodId | None = None
    caption_animation: Literal["auto", "none", "fade", "scale", "bounce", "slide", "shake", "pop"] = "auto"
    caption_mode: Literal["word", "sentence"] = "word"
    emphasis_highlight: bool = True
    # The default payload must not erase a mood preset. The UI flips this on
    # only after the user edits typography or colours manually.
    custom_caption_style: bool = False

    aspect_ratio: AspectRatio = "9:16"

    reframe_mode: Literal["auto", "single", "split", "center"] = "auto"
    manual_focus_x: float | None = Field(default=None, ge=0.0, le=1.0)
    # Gaming facecam layouts. ``auto`` inherits the project selection and then
    # the detection result; ``off`` keeps the existing reframe workflow.
    facecam_layout: Literal[
        "auto", "gameplay_facecam", "gameplay_only", "facecam_only", "off"
    ] = "auto"
    facecam_region: FacecamRegion | None = None
    facecam_position: Literal[
        "auto", "top-left", "top-right", "bottom-left", "bottom-right", "custom"
    ] = "auto"
    facecam_scale: float | None = Field(default=None, ge=0.4, le=2.0)
    facecam_custom: FacecamCustomPosition | None = None
    zoom: bool = False
    zoom_amount: float = Field(default=0.04, ge=0, le=0.2)
    normalize_audio: bool = True
    music_volume: float = Field(default=0.12, ge=0, le=1)
    music_track: str | None = Field(default=None, max_length=160)

    # Output encoding. ``1080p`` and no explicit CRF reproduce the original
    # render byte-for-byte; 720p halves the pixel count for faster drafts.
    output_resolution: Literal["720p", "1080p"] = "1080p"
    video_crf: int | None = Field(default=None, ge=12, le=32)


class AnalysisSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_min_sec: float = Field(default=20.0, ge=8, le=180)
    target_max_sec: float = Field(default=60.0, ge=10, le=300)
    max_clips: int = Field(default=10, ge=1, le=30)
    language: str | None = Field(default=None, max_length=12)
    style: Literal["auto", "podcast", "interview", "educational", "entertainment"] = "auto"
    prompt: str | None = Field(default=None, max_length=600)
    use_scene_detection: bool = True
    # Discovery budget for recorded clips. Older settings without this field
    # keep the Balanced behaviour used by previous releases.
    sensitivity_level: Literal["low", "balanced", "high"] = "balanced"

    @field_validator("target_max_sec")
    @classmethod
    def _max_gt_min(cls, value: float, info) -> float:
        minimum = info.data.get("target_min_sec")
        if minimum is not None and value < minimum:
            raise ValueError("target_max_sec must be >= target_min_sec")
        return value


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    source_type: Literal["upload", "url"] = "upload"
    source_url: str | None = None
    settings: AnalysisSettings = Field(default_factory=AnalysisSettings)


class ProjectUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    settings: AnalysisSettings | None = None


class SourceUrlRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2000)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    source_type: str
    source_url: str | None = None
    original_filename: str | None = None
    status: str
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_channels: int | None = None
    sample_rate: int | None = None
    has_audio: bool = False
    size_bytes: int | None = None
    language: str | None = None
    error: str | None = None
    settings_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    clip_count: int = 0
    approved_count: int = 0
    rendered_count: int = 0
    latest_job: "JobSummary | None" = None
    thumbnail_url: str | None = None


class ProjectListOut(BaseModel):
    items: list[ProjectOut]
    total: int


class StatsOut(BaseModel):
    projects: int
    videos_processed: int
    total_video_seconds: float
    clips_generated: int
    clips_rendered: int
    render_seconds: float
    active_jobs: int


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    kind: str
    status: str
    stage: str
    progress: float
    message: str
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


ProjectOut.model_rebuild()
