"""Facecam detection and layout schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FacecamLayout = Literal["auto", "gameplay_facecam", "gameplay_only", "facecam_only", "off"]
FacecamPosition = Literal[
    "auto", "top-left", "top-right", "bottom-left", "bottom-right", "custom"
]
FacecamComposition = Literal[
    "gameplay_facecam", "gameplay_only", "facecam_only", "multi_region", "unknown"
]


class FacecamRegion(BaseModel):
    """Normalized source-frame rectangle (0..1)."""

    model_config = ConfigDict(extra="forbid")

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(gt=0.0, le=1.0)
    h: float = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _fit_inside_frame(self) -> "FacecamRegion":
        # A drag that ends against an edge is clamped rather than rejected.
        self.w = min(1.0, max(0.02, self.w))
        self.h = min(1.0, max(0.02, self.h))
        self.x = min(max(0.0, self.x), 1.0 - self.w)
        self.y = min(max(0.0, self.y), 1.0 - self.h)
        return self


class FacecamCustomPosition(BaseModel):
    """Normalized top-left of the overlay on the output canvas."""

    model_config = ConfigDict(extra="forbid")

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)


class FacecamSelectionUpdate(BaseModel):
    """User choice of layout, region and overlay placement."""

    model_config = ConfigDict(extra="forbid")

    layout: FacecamLayout = "auto"
    region: FacecamRegion | None = None
    position: FacecamPosition = "auto"
    scale: float = Field(default=1.0, ge=0.4, le=2.0)
    custom: FacecamCustomPosition | None = None


class FacecamSelectionOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    layout: FacecamLayout = "off"
    region: FacecamRegion | None = None
    position: FacecamPosition = "top-right"
    scale: float = 1.0
    custom: FacecamCustomPosition | None = None
    source: str | None = None
    updated_at: str | None = None


class FacecamDetectionOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    composition: FacecamComposition = "unknown"
    detected: bool = False
    region: FacecamRegion | None = None
    regions: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = 0.0
    method: str = "none"
    sampled_frames: int = 0
    detection_rate: float = 0.0
    width: int = 0
    height: int = 0
    duration: float = 0.0
    notes: list[str] = Field(default_factory=list)
    analyzed_at: str | None = None
    version: str | None = None


class FacecamPlanOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    layout: str
    available: bool = True
    source: dict[str, Any] | None = None
    canvas: dict[str, Any] | None = None
    canvas_aspect: float | None = None
    source_aspect: float | None = None
    base_crop: dict[str, Any] | None = None
    facecam_crop: dict[str, Any] | None = None
    overlay: dict[str, Any] | None = None
    notes: list[str] = Field(default_factory=list)


class FacecamStateOut(BaseModel):
    project_id: str
    fingerprint: str = ""
    detection: FacecamDetectionOut
    selection: FacecamSelectionOut
    default_selection: FacecamSelectionOut
    plans: dict[str, FacecamPlanOut] = Field(default_factory=dict)
    canvas: dict[str, Any] = Field(default_factory=dict)
    aspect_ratio: str = "9:16"
    resolution: str = "1080p"
    cached: bool = True
