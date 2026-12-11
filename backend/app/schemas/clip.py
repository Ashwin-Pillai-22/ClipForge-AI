"""Pydantic schemas — clips, transcripts, rendering."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.project import RenderSettings


class ScoreBreakdown(BaseModel):
    hook: float = Field(ge=0, le=100)
    emotion: float = Field(ge=0, le=100)
    standalone: float = Field(ge=0, le=100)
    value: float = Field(ge=0, le=100)
    story: float = Field(ge=0, le=100)
    pacing: float = Field(ge=0, le=100)
    composite: float = Field(ge=0, le=100)


class ClipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    start: float
    end: float
    duration: float
    title: str
    hook: str | None = None
    description: str | None = None
    category: str | None = None
    reason: str | None = None
    transcript: str | None = None
    opening_line: str | None = None
    closing_line: str | None = None
    scores_json: dict[str, Any] = Field(default_factory=dict)
    composite_score: float = 0.0
    potential: Literal["high", "medium", "low"] | None = None
    warnings_json: list[str] = Field(default_factory=list)
    status: str
    render_settings_json: dict[str, Any] = Field(default_factory=dict)
    mood_json: dict[str, Any] = Field(default_factory=dict)
    upload_metadata_json: dict[str, Any] = Field(default_factory=dict)
    metadata_status: str = "NONE"
    metadata_error: str | None = None
    metadata_platform: str = "youtube_shorts"
    metadata_updated_at: datetime | None = None
    file_size: int | None = None
    out_width: int | None = None
    out_height: int | None = None
    render_ms: int | None = None
    render_error: str | None = None
    rendered_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    video_url: str | None = None
    thumbnail_url: str | None = None
    preview_url: str | None = None
    # Derived auto-edit/publish display state. Durable state stays in the
    # existing AutoProcessClip and PublishJob tables.
    editing_status: str = "Waiting for editing"
    editing_preset: str | None = None
    publish_url: str | None = None
    publish_error: str | None = None


class ClipListOut(BaseModel):
    items: list[ClipOut]
    total: int


class ClipUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, ge=0)
    hook: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=60)
    transcript: str | None = Field(default=None, max_length=20000)
    render_settings: RenderSettings | None = None

    @field_validator("end")
    @classmethod
    def _end_positive(cls, value: float | None) -> float | None:
        if value is not None and value <= 0:
            raise ValueError("end must be > 0")
        return value


class ClipRenderRequest(BaseModel):
    render_settings: RenderSettings | None = None


class RenderApprovedRequest(BaseModel):
    clip_ids: list[str] | None = None
    render_settings: RenderSettings | None = None
    force: bool = False


class TranscriptSegment(BaseModel):
    id: int = 0
    start: float
    end: float
    text: str
    speaker: str | None = None
    words: list[dict[str, Any]] = Field(default_factory=list)


class TranscriptOut(BaseModel):
    project_id: str
    language: str | None = None
    language_probability: float | None = None
    duration: float | None = None
    model: str | None = None
    segments: list[dict[str, Any]] = Field(default_factory=list)
    words: list[dict[str, Any]] = Field(default_factory=list)
    word_count: int = 0


class ExportOut(BaseModel):
    clip_id: str
    project_id: str
    project_title: str
    title: str
    filename: str
    duration: float
    width: int | None = None
    height: int | None = None
    file_size: int | None = None
    rendered_at: datetime | None = None
    video_url: str
    thumbnail_url: str | None = None
    download_url: str
    is_live: bool = False
    editing_status: str = "Waiting for editing"
    editing_preset: str | None = None
    publish_url: str | None = None
    publish_error: str | None = None


class ExportListOut(BaseModel):
    items: list[ExportOut]
    total: int
    total_bytes: int


class ClipStatusResponse(BaseModel):
    clip: ClipOut
    message: str


ClipStatus = Literal["SUGGESTED", "APPROVED", "REJECTED", "RENDERING", "COMPLETED", "FAILED"]
