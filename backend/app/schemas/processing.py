"""Processing / system schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CapabilityStatus(BaseModel):
    available: bool
    detail: str


class WhisperCapability(BaseModel):
    installed: bool
    model: str
    device: str
    compute_type: str
    cuda_devices: int
    detail: str


class LLMCapability(BaseModel):
    provider: str
    model: str
    healthy: bool
    message: str


class StorageCapability(BaseModel):
    root: str
    free_bytes: int
    total_bytes: int


class SystemCapabilities(BaseModel):
    ffmpeg: CapabilityStatus
    ffprobe: CapabilityStatus
    whisper: WhisperCapability
    llm: LLMCapability
    storage: StorageCapability
    caption_presets: list[dict[str, str]]
    fonts: list[str]
    moods: list[dict[str, str]] = Field(default_factory=list)
    animations: list[str] = Field(default_factory=list)
    aspect_ratios: list[str] = Field(default_factory=list)
    limits: dict[str, Any]
    setup_hints: list[str] = Field(default_factory=list)


class MusicTrack(BaseModel):
    name: str
    size: int


class MusicListOut(BaseModel):
    items: list[MusicTrack]
