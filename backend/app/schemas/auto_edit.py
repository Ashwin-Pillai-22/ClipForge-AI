"""Persistent global Auto Edit & Upload defaults.

The row is a single JSON document so new preferences are additive and old
installations keep working without a schema rewrite. Editing and uploading are
disabled by default and public uploads always require an explicit opt-in.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auto_process import AutoProcessConfig, EditingPreset, UploadDestination

OutputFormat = Literal["9:16", "16:9"]


class AutoEditSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_edit_enabled: bool = False
    auto_upload_enabled: bool = False
    output_format: OutputFormat = "9:16"
    upload_destination: UploadDestination = "shorts"
    preset: EditingPreset = "viral_shorts"
    # Public uploads need this explicit opt-in even if visibility is public.
    allow_public_uploads: bool = False
    # Master switches are merged into the stored config when a run is created.
    config: AutoProcessConfig = Field(default_factory=AutoProcessConfig)


class AutoEditSettingsUpdate(BaseModel):
    """Partial update; omitted fields keep their current value."""

    model_config = ConfigDict(extra="forbid")

    auto_edit_enabled: bool | None = None
    auto_upload_enabled: bool | None = None
    output_format: OutputFormat | None = None
    upload_destination: UploadDestination | None = None
    preset: EditingPreset | None = None
    allow_public_uploads: bool | None = None
    config: AutoProcessConfig | None = None


class AutoEditSettingsOut(AutoEditSettings):
    youtube_connected: bool = False
    updated_at: datetime | None = None
