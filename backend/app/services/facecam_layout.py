"""Deterministic geometry for gaming facecam / gameplay layouts.

The renderer (FFmpeg) and the browser preview must agree pixel for pixel, so
this module is the single source of truth for every crop and overlay rectangle.
All public helpers return source-frame pixels plus a normalized mirror that the
frontend can apply directly with CSS.

Layouts
-------
``gameplay_facecam``
    Crop gameplay to the largest area that excludes the embedded facecam,
    reframe it to the output canvas and overlay the extracted facecam.
``gameplay_only``
    The same gameplay crop without the overlay.
``facecam_only``
    Crop the facecam region and reframe it to fill the output canvas.

Nothing here assumes a fixed corner: the facecam rect always comes from
detection (or a manual override).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

FACE_CAM_LAYOUTS = ("gameplay_facecam", "gameplay_only", "facecam_only")
POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "custom")

# Overlay width as a fraction of the canvas width before the user's scale.
_OVERLAY_BASE_FRACTION = {"portrait": 0.34, "square": 0.30, "landscape": 0.26}
# Space kept between an overlay corner and the canvas edge.
_OVERLAY_MARGIN_FRACTION = 0.035


@dataclass(frozen=True)
class Rect:
    """An integer pixel rectangle."""

    x: int
    y: int
    w: int
    h: int

    @property
    def area(self) -> int:
        return self.w * self.h

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    def normalized(self, width: int, height: int) -> dict[str, float]:
        return {
            "x": round(self.x / max(1, width), 6),
            "y": round(self.y / max(1, height), 6),
            "w": round(self.w / max(1, width), 6),
            "h": round(self.h / max(1, height), 6),
        }


def even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def clamp_region(
    region: Mapping[str, Any] | None,
    *,
    min_size: float = 0.04,
) -> tuple[float, float, float, float]:
    """Clamp a normalized facecam region into the frame.

    Raises ``ValueError`` only when the payload is structurally unusable; a
    slightly out-of-bounds rect is clamped instead of rejected so a manual drag
    against an edge still works.
    """

    if not region:
        raise ValueError("A facecam region is required.")
    try:
        x = float(region.get("x", 0.0))
        y = float(region.get("y", 0.0))
        w = float(region.get("w", 0.0))
        h = float(region.get("h", 0.0))
    except (TypeError, ValueError) as exc:  # pragma: no cover - schema validates first
        raise ValueError("Facecam region values must be numbers.") from exc

    w = max(min_size, min(1.0, w))
    h = max(min_size, min(1.0, h))
    x = max(0.0, min(1.0 - w, x))
    y = max(0.0, min(1.0 - h, y))
    return (round(x, 6), round(y, 6), round(w, 6), round(h, 6))


def region_to_rect(
    region: Mapping[str, Any],
    width: int,
    height: int,
    *,
    min_size: float = 0.04,
) -> Rect:
    x, y, w, h = clamp_region(region, min_size=min_size)
    rect_w = min(width, even(w * width))
    rect_h = min(height, even(h * height))
    rect_x = max(0, min(width - rect_w, even(x * width)))
    rect_y = max(0, min(height - rect_h, even(y * height)))
    return Rect(rect_x, rect_y, rect_w, rect_h)


def fit_to_aspect(rect: Rect, aspect: float) -> Rect:
    """Largest rect with ``aspect`` (w/h) contained in ``rect``, centred."""

    if rect.w <= 0 or rect.h <= 0 or aspect <= 0:
        return rect
    current = rect.w / rect.h
    if current > aspect:
        new_w = min(rect.w, even(rect.h * aspect))
        return Rect(rect.x + (rect.w - new_w) // 2, rect.y, new_w, rect.h)
    new_h = min(rect.h, even(rect.w / aspect))
    return Rect(rect.x, rect.y + (rect.h - new_h) // 2, rect.w, new_h)


def gameplay_rect(facecam: Rect, width: int, height: int) -> tuple[Rect, list[str]]:
    """Largest axis-aligned gameplay area that does not contain the facecam."""

    notes: list[str] = []
    candidates: list[Rect] = []
    # Keep at least 15% of the frame on the chosen side so a facecam glued to an
    # edge does not produce a sliver.
    min_share = 0.15
    if facecam.x >= width * min_share:
        candidates.append(Rect(0, 0, facecam.x, height))
    if facecam.x + facecam.w <= width * (1 - min_share):
        right_x = facecam.x + facecam.w
        candidates.append(Rect(right_x, 0, width - right_x, height))
    if facecam.y >= height * min_share:
        candidates.append(Rect(0, 0, width, facecam.y))
    if facecam.y + facecam.h <= height * (1 - min_share):
        below_y = facecam.y + facecam.h
        candidates.append(Rect(0, below_y, width, height - below_y))

    if not candidates:
        notes.append(
            "The facecam covers most of the frame; gameplay uses a centred crop."
        )
        return Rect(0, 0, width, height), notes

    best = max(candidates, key=lambda rect: rect.area)
    if best.area < width * height * 0.12:
        notes.append("Only a narrow gameplay strip remains beside the facecam.")
    return best, notes


def overlay_rect(
    *,
    canvas_width: int,
    canvas_height: int,
    facecam_aspect: float,
    position: str = "top-right",
    scale: float = 1.0,
    custom: Mapping[str, Any] | None = None,
) -> Rect:
    """Place the facecam overlay on the output canvas."""

    canvas_aspect = canvas_width / max(1, canvas_height)
    if canvas_aspect < 0.8:
        key = "portrait"
    elif canvas_aspect < 1.25:
        key = "square"
    else:
        key = "landscape"

    scale = max(0.4, min(2.0, float(scale or 1.0)))
    target_w = canvas_width * _OVERLAY_BASE_FRACTION[key] * scale
    target_w = max(canvas_width * 0.12, min(canvas_width * 0.62, target_w))
    target_h = target_w / max(0.2, facecam_aspect)
    max_h = canvas_height * 0.62
    if target_h > max_h:
        target_h = max_h
        target_w = target_h * facecam_aspect

    width = min(canvas_width - 4, even(target_w))
    height = min(canvas_height - 4, even(target_h))
    margin = max(4, even(canvas_width * _OVERLAY_MARGIN_FRACTION))

    normalized_position = str(position or "top-right")
    if normalized_position == "custom" and custom:
        try:
            cx = float(custom.get("x", 0.0))
            cy = float(custom.get("y", 0.0))
        except (TypeError, ValueError):  # pragma: no cover - schema validates first
            cx, cy = 0.0, 0.0
        x = int(round(max(0.0, min(1.0, cx)) * canvas_width))
        y = int(round(max(0.0, min(1.0, cy)) * canvas_height))
    elif normalized_position == "top-left":
        x, y = margin, margin
    elif normalized_position == "bottom-left":
        x, y = margin, canvas_height - height - margin
    elif normalized_position == "bottom-right":
        x, y = canvas_width - width - margin, canvas_height - height - margin
    else:  # top-right and any unknown value
        x, y = canvas_width - width - margin, margin

    x = max(0, min(canvas_width - width, x))
    y = max(0, min(canvas_height - height, y))
    return Rect(x, y, width, height)


def _canvas_kind(canvas_width: int, canvas_height: int) -> str:
    aspect = canvas_width / max(1, canvas_height)
    if aspect < 0.8:
        return "portrait"
    if aspect < 1.25:
        return "square"
    return "landscape"


def plan_layouts(
    *,
    source_width: int,
    source_height: int,
    facecam_region: Mapping[str, Any] | None,
    canvas_width: int,
    canvas_height: int,
    position: str = "top-right",
    scale: float = 1.0,
    custom: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build the three layout plans for the given source and canvas."""

    source_width = max(2, int(source_width))
    source_height = max(2, int(source_height))
    canvas_width = max(2, int(canvas_width))
    canvas_height = max(2, int(canvas_height))
    canvas_aspect = canvas_width / canvas_height
    source_aspect = source_width / source_height

    plans: dict[str, dict[str, Any]] = {}
    facecam_rect: Rect | None = None
    if facecam_region:
        try:
            facecam_rect = region_to_rect(facecam_region, source_width, source_height)
        except ValueError:
            facecam_rect = None

    base_notes: list[str] = []
    if facecam_rect is not None:
        gameplay, base_notes = gameplay_rect(facecam_rect, source_width, source_height)
    else:
        gameplay = Rect(0, 0, source_width, source_height)
        base_notes = ["No facecam region is available; using the full frame."]

    gameplay_fit = fit_to_aspect(gameplay, canvas_aspect)

    def plan(
        layout: str,
        *,
        base: Rect,
        cam: Rect | None,
        overlay: Rect | None,
        notes: list[str],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "layout": layout,
            "available": True,
            "source": {"width": source_width, "height": source_height},
            "canvas": {"width": canvas_width, "height": canvas_height},
            "canvas_aspect": round(canvas_aspect, 6),
            "source_aspect": round(source_aspect, 6),
            "base_crop": {**base.to_dict(), "normalized": base.normalized(source_width, source_height)},
            "facecam_crop": (
                {**cam.to_dict(), "normalized": cam.normalized(source_width, source_height)}
                if cam
                else None
            ),
            "overlay": (
                {**overlay.to_dict(), "normalized": overlay.normalized(canvas_width, canvas_height)}
                if overlay
                else None
            ),
            "notes": notes,
        }
        return payload

    # Gameplay only ---------------------------------------------------------
    plans["gameplay_only"] = plan(
        "gameplay_only",
        base=gameplay_fit,
        cam=None,
        overlay=None,
        notes=[*base_notes, "Facecam excluded from the gameplay crop."],
    )

    # Facecam only ----------------------------------------------------------
    if facecam_rect is not None:
        facecam_fit = fit_to_aspect(facecam_rect, canvas_aspect)
        plans["facecam_only"] = plan(
            "facecam_only",
            base=facecam_fit,
            cam=None,
            overlay=None,
            notes=["Facecam region reframed to fill the canvas."],
        )

        # Gameplay + facecam -------------------------------------------------
        facecam_aspect = facecam_rect.w / max(1, facecam_rect.h)
        overlay = overlay_rect(
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            facecam_aspect=facecam_aspect,
            position=position,
            scale=scale,
            custom=custom,
        )
        plans["gameplay_facecam"] = plan(
            "gameplay_facecam",
            base=gameplay_fit,
            cam=facecam_rect,
            overlay=overlay,
            notes=[*base_notes, f"Facecam overlaid at {position}."],
        )
    else:
        plans["facecam_only"] = {
            "layout": "facecam_only",
            "available": False,
            "notes": ["Select a facecam region to use this layout."],
        }
        plans["gameplay_facecam"] = {
            "layout": "gameplay_facecam",
            "available": False,
            "notes": ["Select a facecam region to use this layout."],
        }

    return plans


def default_position(region: Mapping[str, Any] | None) -> str:
    """Infer the nearest corner so the preview starts where the facecam is."""

    if not region:
        return "top-right"
    cx = float(region.get("x", 0.0)) + float(region.get("w", 0.0)) / 2
    cy = float(region.get("y", 0.0)) + float(region.get("h", 0.0)) / 2
    horizontal = "right" if cx >= 0.5 else "left"
    vertical = "bottom" if cy >= 0.5 else "top"
    return f"{vertical}-{horizontal}"


def normalized_overlay(
    *,
    canvas_width: int,
    canvas_height: int,
    facecam_region: Mapping[str, Any] | None,
    source_width: int,
    source_height: int,
    position: str,
    scale: float,
    custom: Mapping[str, Any] | None = None,
) -> dict[str, float] | None:
    """Convenience helper used by tests and the renderer."""

    if not facecam_region:
        return None
    rect = region_to_rect(facecam_region, source_width, source_height)
    overlay = overlay_rect(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        facecam_aspect=rect.w / max(1, rect.h),
        position=position,
        scale=scale,
        custom=custom,
    )
    return overlay.normalized(canvas_width, canvas_height)


@dataclass
class LayoutSummary:
    """Small serializable summary of the selected plan."""

    layout: str
    base_crop: dict[str, Any]
    facecam_crop: dict[str, Any] | None = None
    overlay: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout": self.layout,
            "base_crop": self.base_crop,
            "facecam_crop": self.facecam_crop,
            "overlay": self.overlay,
            "notes": self.notes,
        }


def summarize(plan: Mapping[str, Any]) -> LayoutSummary:
    return LayoutSummary(
        layout=str(plan.get("layout") or ""),
        base_crop=dict(plan.get("base_crop") or {}),
        facecam_crop=dict(plan["facecam_crop"]) if plan.get("facecam_crop") else None,
        overlay=dict(plan["overlay"]) if plan.get("overlay") else None,
        notes=list(plan.get("notes") or []),
    )
