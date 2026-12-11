"""Gaming facecam detection.

Gaming videos come in three shapes: gameplay only, gameplay with a small
embedded facecam panel, and facecam-only (a talking-head recording). The panel
is *not* assumed to sit in a corner: faces are detected with a dedicated
face-detection model, tracked across sampled frames, then expanded into the
surrounding webcam panel.

Accuracy is deliberately conservative. A request needs detector confidence,
plausible face geometry, a persistent temporal track, and a panel-sized
overlay that leaves gameplay visible. Otherwise the result is
``gameplay_only`` / "No face cam detected" and the existing manual selection
path remains available.

The pure core (:func:`_analyze_samples`) has no OpenCV dependency so the
classification logic can be unit tested without decoding video.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.core.logging import get_logger
from app.services.face_tracker import ScoredFace, _Detector, detector_signature
from app.services.facecam_layout import FACE_CAM_LAYOUTS, default_position, plan_layouts

logger = get_logger("services.facecam")

try:  # pragma: no cover - optional dependency
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

DETECTOR_VERSION = "facecam-v2"

# Sampling ------------------------------------------------------------------
INITIAL_SAMPLE_FRAMES = 32
ADAPTIVE_SAMPLE_FRAMES = 16
MAX_SAMPLE_FRAMES = INITIAL_SAMPLE_FRAMES + ADAPTIVE_SAMPLE_FRAMES
MIN_SAMPLE_FRAMES = 12
DETECT_WIDTH = 640
TILE_COVERAGE = 0.62

# Face evidence --------------------------------------------------------------
MIN_FACE_CONFIDENCE = 0.50
MIN_HAAR_CONFIDENCE = 0.68
MIN_AUTO_CONFIDENCE = 0.45
MIN_DETECTION_RATE = 0.42
MIN_CONSECUTIVE_FRAMES = 5
MIN_FACE_PIXELS = 26
MIN_FACE_HEIGHT_PIXELS = 22
MAX_FACE_WIDTH = 0.58
MAX_FACE_HEIGHT = 0.78
MIN_FACE_ASPECT = 0.42
EDGE_CROP_FACE_ASPECT = 0.32
MAX_FACE_ASPECT = 1.35
MAX_FACE_ASPECT_VARIATION = 0.28
MAX_TRACK_SPREAD = 0.22
MAX_TRACK_MOTION = 0.10
NMS_IOU = 0.40
MAX_FACES_PER_FRAME = 6

# Panel geometry -------------------------------------------------------------
PANEL_WIDTH_FACTOR = 2.35
PANEL_HEIGHT_FACTOR = 3.0
MIN_PANEL_ASPECT = 0.72
MAX_PANEL_ASPECT = 1.55
MAX_PANEL_AREA = 0.30
MAX_EDGE_DISTANCE = 0.14
MIN_PANEL_EDGE_GRADIENT = 12.0
# A facecam layout is only auto-selected when at least this share of the frame
# remains as a gameplay strip. A centred, very large face-like region is more
# likely a talking head or a false positive, so the existing reframe is safer.
MIN_GAMEPLAY_SHARE = 0.25

COMPOSITIONS = ("gameplay_facecam", "gameplay_only", "facecam_only", "multi_region", "unknown")
_FACE_FIELDS = ("x", "y", "w", "h", "score")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _current_detector_signature() -> str:
    try:
        from app.config import settings

        return detector_signature(settings.storage_path / "models")
    except Exception:  # pragma: no cover - config should always be available
        return detector_signature()


def source_fingerprint(path: Path) -> str:
    """Stable cache key for a source file, detector backend and code version."""
    try:
        stat = path.stat()
        raw = (
            f"{DETECTOR_VERSION}:{_current_detector_signature()}:{path.resolve()}:"
            f"{stat.st_size}:{stat.st_mtime_ns}"
        )
    except OSError:
        raw = f"{DETECTOR_VERSION}:{_current_detector_signature()}:{path}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass
class FaceSample:
    """Detected faces in one sampled frame (normalized centre + size + score)."""

    t: float
    # Tuples are ``(cx, cy, w, h, score)``. Four-tuples are accepted from legacy
    #/custom detectors and receive a neutral confidence score.
    faces: list[tuple[float, float, float, float, float]] = field(default_factory=list)


@dataclass
class FacecamDetection:
    composition: str = "unknown"
    detected: bool = False
    region: dict[str, float] | None = None
    regions: list[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    method: str = "none"
    sampled_frames: int = 0
    detection_rate: float = 0.0
    width: int = 0
    height: int = 0
    duration: float = 0.0
    notes: list[str] = field(default_factory=list)
    analyzed_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "composition": self.composition,
            "detected": self.detected,
            "region": self.region,
            "regions": self.regions,
            "confidence": round(float(self.confidence), 4),
            "method": self.method,
            "sampled_frames": self.sampled_frames,
            "detection_rate": round(float(self.detection_rate), 4),
            "width": self.width,
            "height": self.height,
            "duration": round(float(self.duration), 3),
            "notes": self.notes,
            "analyzed_at": self.analyzed_at or _now(),
            "version": DETECTOR_VERSION,
        }


def _as_face_tuple(face: Any) -> tuple[float, float, float, float, float]:
    if isinstance(face, ScoredFace):
        return (face.x, face.y, face.w, face.h, face.score)
    if hasattr(face, "x") and hasattr(face, "y") and hasattr(face, "w") and hasattr(face, "h"):
        return (
            float(face.x),
            float(face.y),
            float(face.w),
            float(face.h),
            float(getattr(face, "score", 0.75)),
        )
    values = tuple(face)
    if len(values) < 4:
        raise ValueError("A face detection needs x, y, width and height.")
    score = values[4] if len(values) > 4 else 0.75
    return (float(values[0]), float(values[1]), float(values[2]), float(values[3]), float(score))


def _face_box(face: Any) -> tuple[float, float, float, float]:
    return _as_face_tuple(face)[:4]


def _face_score(face: Any) -> float:
    return _clamp(_as_face_tuple(face)[4], 0.0, 1.0)


def _face_area(face: Any) -> float:
    _cx, _cy, w, h, _score = _as_face_tuple(face)
    return max(0.0, w) * max(0.0, h)


def _face_rank(face: Any) -> float:
    # Confidence leads; area breaks ties between full-frame and tiled passes.
    return _face_score(face) + 0.04 * min(0.25, _face_area(face))


@dataclass
class _Track:
    """One face followed across sampled frames."""

    points: list[tuple[int, tuple[float, float, float, float, float]]] = field(default_factory=list)

    def add(self, index: int, face: tuple[float, float, float, float, float]) -> None:
        self.points.append((index, face))

    @property
    def frames(self) -> set[int]:
        return {index for index, _face in self.points}

    @property
    def faces(self) -> list[tuple[float, float, float, float, float]]:
        return [face for _index, face in self.points]

    @property
    def last(self) -> tuple[float, float, float, float, float]:
        return self.points[-1][1]

    @property
    def median_face(self) -> tuple[float, float, float, float, float]:
        faces = self.faces
        return (
            _median([f[0] for f in faces]),
            _median([f[1] for f in faces]),
            _median([f[2] for f in faces]),
            _median([f[3] for f in faces]),
            _median([f[4] for f in faces]),
        )

    def motion(self) -> float:
        steps: list[float] = []
        for (index0, face0), (index1, face1) in zip(self.points, self.points[1:]):
            elapsed = max(1, index1 - index0)
            steps.append(math.hypot(face1[0] - face0[0], face1[1] - face0[1]) / elapsed)
        return _mean(steps)

    def spread(self) -> float:
        median = self.median_face
        return _mean(
            [math.hypot(face[0] - median[0], face[1] - median[1]) for face in self.faces]
        )

    def longest_run(self, max_gap: int = 1) -> int:
        indices = sorted(self.frames)
        if not indices:
            return 0
        best = 1
        current = 1
        previous = indices[0]
        for index in indices[1:]:
            current = current + 1 if index - previous <= max_gap else 1
            best = max(best, current)
            previous = index
        return best

    @property
    def rate(self) -> float:
        return len(self.frames)


def _cluster_faces(samples: Sequence[FaceSample]) -> list[_Track]:
    """Associate detections into tracks using position, size and velocity.

    A stable UI portrait can pass an IoU-only test, while a genuinely moving
    facecam can drift outside a fixed box. Tracking against the previous sample
    with a size-relative motion allowance handles both cases conservatively.
    """

    tracks: list[_Track] = []
    for index, sample in enumerate(samples):
        for face in sorted(sample.faces, key=_face_rank, reverse=True):
            cx, cy, w, h, _score = face
            best: _Track | None = None
            best_cost = 1e9
            for track in tracks:
                if index in track.frames:
                    continue
                median = track.median_face
                size_ratio = max(w, median[2]) / max(0.001, min(w, median[2]))
                if size_ratio > 1.9:
                    continue
                last = track.last
                elapsed = max(1, index - track.points[-1][0])
                step = math.hypot(cx - last[0], cy - last[1]) / elapsed
                max_step = max(0.045, min(0.14, last[2] * 1.5))
                if step > max_step:
                    continue
                med_distance = math.hypot(cx - median[0], cy - median[1])
                max_distance = max(0.10, min(0.34, max(w, median[2]) * 3.2))
                if med_distance > max_distance:
                    continue
                cost = (
                    step / max_step
                    + med_distance / max_distance
                    + abs(math.log(max(0.01, size_ratio))) * 0.35
                )
                if cost < best_cost:
                    best, best_cost = track, cost
            if best is None:
                best = _Track()
                tracks.append(best)
            best.add(index, face)
    return tracks


def _group_tracks(tracks: Sequence[_Track]) -> list[list[_Track]]:
    """Merge nearby faces that share one webcam panel (e.g. two streamers)."""

    groups: list[list[_Track]] = []
    for track in sorted(tracks, key=lambda item: len(item.frames), reverse=True):
        median = track.median_face
        target: list[_Track] | None = None
        for group in groups:
            group_median = group[0].median_face
            distance = math.hypot(median[0] - group_median[0], median[1] - group_median[1])
            if distance <= 0.20 and abs(median[3] - group_median[3]) <= 0.22:
                target = group
                break
        if target is None:
            groups.append([track])
        else:
            target.append(track)
    return groups


def _gameplay_strip_share(region: Mapping[str, Any] | None) -> float:
    """Largest full-width/height strip left outside a facecam region."""
    if not region:
        return 1.0
    x = _clamp(float(region.get("x") or 0.0), 0.0, 1.0)
    y = _clamp(float(region.get("y") or 0.0), 0.0, 1.0)
    w = _clamp(float(region.get("w") or 0.0), 0.0, 1.0)
    h = _clamp(float(region.get("h") or 0.0), 0.0, 1.0)
    return max(x, 1.0 - (x + w), y, 1.0 - (y + h))


def _edge_distance(region: Mapping[str, Any]) -> float:
    x = float(region.get("x") or 0.0)
    y = float(region.get("y") or 0.0)
    w = float(region.get("w") or 0.0)
    h = float(region.get("h") or 0.0)
    return max(0.0, min(x, y, 1.0 - (x + w), 1.0 - (y + h)))


def _panel_from_faces(
    faces: Sequence[Any],
    spread: float = 0.0,
    *,
    width: int = 0,
    height: int = 0,
) -> dict[str, float]:
    """Expand a tracked face box into the surrounding head-and-shoulders panel."""

    boxes = [_face_box(face) for face in faces]
    if not boxes:
        return {"x": 0.0, "y": 0.0, "w": 0.0, "h": 0.0}
    # Use tracked extremes so a drifting face cam (or two people in one panel)
    # expands the region to cover every observed face, not just the median one.
    left = min(box[0] - box[2] / 2 for box in boxes)
    right = max(box[0] + box[2] / 2 for box in boxes)
    top = min(box[1] - box[3] / 2 for box in boxes)
    bottom = max(box[1] + box[3] / 2 for box in boxes)
    face_w = _median([box[2] for box in boxes])
    face_h = _median([box[3] for box in boxes])

    pad_x = face_w * 0.55 + spread * 0.50
    pad_top = face_h * 0.35
    pad_bottom = face_h * 1.35
    x = left - pad_x
    y = top - pad_top
    panel_w = max(0.04, right - left + pad_x * 2)
    panel_h = max(0.04, bottom - top + pad_top + pad_bottom)

    aspect = panel_w / max(0.001, panel_h)
    if aspect < MIN_PANEL_ASPECT:
        panel_w = panel_h * MIN_PANEL_ASPECT
    elif aspect > MAX_PANEL_ASPECT:
        panel_h = panel_w / MAX_PANEL_ASPECT

    center_x = _median([box[0] for box in boxes])
    center_y = _median([box[1] for box in boxes])
    x = center_x - panel_w / 2
    y = center_y - panel_h * (0.42 if len(boxes) == 1 else 0.48)

    # Keep a border-facing panel glued to its edge; a face cam inset from an
    # edge keeps its measured position.
    source_width = max(1, width)
    source_height = max(1, height)
    pixel_step_x = 8.0 / source_width
    pixel_step_y = 8.0 / source_height
    if x < pixel_step_x * 2:
        x = 0.0
    if y < pixel_step_y * 2:
        y = 0.0
    if x + panel_w > 1.0 - pixel_step_x * 2:
        x = 1.0 - panel_w
    if y + panel_h > 1.0 - pixel_step_y * 2:
        y = 1.0 - panel_h

    panel_w = min(1.0, panel_w)
    panel_h = min(1.0, panel_h)
    x = _clamp(x, 0.0, 1.0 - panel_w)
    y = _clamp(y, 0.0, 1.0 - panel_h)
    return {
        "x": round(x, 4),
        "y": round(y, 4),
        "w": round(panel_w, 4),
        "h": round(panel_h, 4),
    }


def _panel_from_face(cx: float, cy: float, w: float, h: float) -> dict[str, float]:
    """Compatibility wrapper for callers using a single face box."""
    return _panel_from_faces([(cx, cy, w, h, 0.75)])


def _face_is_plausible(face: Any, *, width: int, height: int, method: str) -> bool:
    """Reject boxes that cannot be a real human face in this source frame."""

    cx, cy, w, h, score = _as_face_tuple(face)
    if w <= 0 or h <= 0:
        return False
    min_score = MIN_HAAR_CONFIDENCE if "haar" in str(method).lower() else MIN_FACE_CONFIDENCE
    if score < min_score:
        return False
    if w * max(1, width) < MIN_FACE_PIXELS or h * max(1, height) < MIN_FACE_HEIGHT_PIXELS:
        return False
    if w > MAX_FACE_WIDTH or h > MAX_FACE_HEIGHT:
        return False
    aspect = w / max(0.001, h)
    near_edge = cx < 0.09 or cx > 0.91 or cy < 0.09 or cy > 0.91
    min_aspect = EDGE_CROP_FACE_ASPECT if near_edge else MIN_FACE_ASPECT
    return min_aspect <= aspect <= MAX_FACE_ASPECT


def _iou(
    a: tuple[float, float, float, float, float],
    b: tuple[float, float, float, float, float],
) -> float:
    ax, ay, aw, ah, _as = a
    bx, by, bw, bh, _bs = b
    ax0, ay0 = ax - aw / 2, ay - ah / 2
    ax1, ay1 = ax + aw / 2, ay + ah / 2
    bx0, by0 = bx - bw / 2, by - bh / 2
    bx1, by1 = bx + bw / 2, by + bh / 2
    inter_w = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    inter_h = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = inter_w * inter_h
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _same_detection(
    a: tuple[float, float, float, float, float],
    b: tuple[float, float, float, float, float],
) -> bool:
    """Catch tiled duplicates that overlap by centre/size but not enough for IoU."""

    distance = math.hypot(a[0] - b[0], a[1] - b[1])
    size = max(a[2], b[2], 0.001)
    ratio = max(a[2], b[2]) / max(0.001, min(a[2], b[2]))
    return distance <= size * 0.55 and ratio <= 1.8


def _dedupe_faces(faces: Sequence[Any], threshold: float = NMS_IOU) -> list[Any]:
    """Score-aware NMS. Prefer the confident detection, not merely the largest."""

    normalized = [_as_face_tuple(face) for face in faces]
    kept: list[tuple[float, float, float, float, float]] = []
    for face in sorted(normalized, key=_face_rank, reverse=True):
        if all(_iou(face, other) < threshold and not _same_detection(face, other) for other in kept):
            kept.append(face)
        if len(kept) >= MAX_FACES_PER_FRAME:
            break
    return kept


def _longest_group_run(group: Sequence[_Track]) -> int:
    frames: set[int] = set()
    for track in group:
        frames.update(track.frames)
    indices = sorted(frames)
    if not indices:
        return 0
    best = current = 1
    previous = indices[0]
    for index in indices[1:]:
        current = current + 1 if index - previous <= 1 else 1
        best = max(best, current)
        previous = index
    return best


def _group_metrics(group: Sequence[_Track], total: int) -> dict[str, float]:
    frames: set[int] = set()
    scores: list[float] = []
    weights: list[float] = []
    spreads: list[float] = []
    motions: list[float] = []
    size_values: list[float] = []
    for track in group:
        frames.update(track.frames)
        for face in track.faces:
            scores.append(face[4])
            weights.append(max(0.001, face[2] * face[3]))
        spreads.append(track.spread())
        motions.append(track.motion())
        size_values.extend(face[2] for face in track.faces)

    rate = len(frames) / max(1, total)
    run = _longest_group_run(group)
    run_ratio = run / max(1, total)
    mean_score = (
        sum(score * weight for score, weight in zip(scores, weights)) / sum(weights)
        if weights
        else 0.0
    )
    spread = _mean(spreads)
    stability = 1.0 - _clamp(spread / MAX_TRACK_SPREAD, 0.0, 1.0)
    mean_size = _mean(size_values)
    sizevariation = (
        math.sqrt(_mean([(value - mean_size) ** 2 for value in size_values]))
        / max(0.01, mean_size)
        if size_values
        else 1.0
    )
    consistency = 1.0 - _clamp(sizevariation / MAX_FACE_ASPECT_VARIATION, 0.0, 1.0)
    motion = _mean(motions)
    motion_penalty = 1.0 - 0.65 * _clamp(motion / MAX_TRACK_MOTION, 0.0, 1.0)
    score = (
        mean_score
        * (0.45 + 0.55 * rate)
        * (0.65 + 0.35 * stability)
        * (0.75 + 0.25 * consistency)
        * (0.75 + 0.25 * run_ratio)
        * motion_penalty
    )
    return {
        "rate": rate,
        "run": float(run),
        "run_ratio": run_ratio,
        "mean_score": mean_score,
        "spread": spread,
        "size_variation": sizevariation,
        "motion": motion,
        "score": _clamp(score, 0.0, 1.0),
    }


def _is_facecam_only_face(faces: Sequence[Any]) -> bool:
    if not faces:
        return False
    cx = _median([face[0] for face in faces])
    cy = _median([face[1] for face in faces])
    w = _median([face[2] for face in faces])
    h = _median([face[3] for face in faces])
    return w >= 0.22 and w * h >= 0.045 and abs(cx - 0.5) <= 0.24 and abs(cy - 0.5) <= 0.24


def _edge_map(frame: Any) -> Any:
    """Compute a cheap gradient map used only to refine an accepted panel."""
    if cv2 is None:
        return None
    height, width = frame.shape[:2]
    scale = min(1.0, DETECT_WIDTH / max(1, width))
    if scale < 1.0:
        frame = cv2.resize(
            frame,
            (max(2, int(width * scale)), max(2, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    sx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    sy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(sx, sy)


def _boundary_score(region: Mapping[str, Any], edge_map: Any) -> float:
    if edge_map is None:
        return 0.0
    height, width = edge_map.shape[:2]
    x0 = int(_clamp(float(region.get("x") or 0.0), 0.0, 1.0) * width)
    y0 = int(_clamp(float(region.get("y") or 0.0), 0.0, 1.0) * height)
    x1 = int(_clamp(float((region.get("x") or 0.0) + (region.get("w") or 0.0)), 0.0, 1.0) * width)
    y1 = int(_clamp(float((region.get("y") or 0.0) + (region.get("h") or 0.0)), 0.0, 1.0) * height)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return 0.0
    band = max(1, round(width * 0.004))
    top = edge_map[y0 : min(height, y0 + band), x0:x1]
    bottom = edge_map[max(0, y1 - band) : y1, x0:x1]
    left = edge_map[y0:y1, x0 : min(width, x0 + band)]
    right = edge_map[y0:y1, max(0, x1 - band) : x1]
    return float(_mean([float(top.mean()), float(bottom.mean()), float(left.mean()), float(right.mean())]))


def _refine_panel(
    panel: dict[str, float],
    faces: Sequence[Any],
    edge_maps: Sequence[Any],
    *,
    width: int,
    height: int,
    allow_large: bool,
) -> tuple[dict[str, float], float]:
    """Snap the panel to a visible overlay boundary when one is measurable."""

    usable = [edge for edge in edge_maps if edge is not None][:8]
    if not usable:
        return panel, 0.0
    baseline = _mean([_boundary_score(panel, edge) for edge in usable])
    face_bounds = [
        (
            _clamp(face[0] - face[2] / 2, 0.0, 1.0),
            _clamp(face[1] - face[3] / 2, 0.0, 1.0),
            _clamp(face[0] + face[2] / 2, 0.0, 1.0),
            _clamp(face[1] + face[3] / 2, 0.0, 1.0),
        )
        for face in faces
    ]
    best_panel, best_score = panel, baseline
    for width_factor in (0.88, 1.0, 1.12, 1.26):
        for height_factor in (0.88, 1.0, 1.12, 1.26):
            for dx in (-0.012, 0.0, 0.012):
                for dy in (-0.012, 0.0, 0.012):
                    candidate = dict(panel)
                    candidate["w"] = round(_clamp(panel["w"] * width_factor, 0.05, 1.0), 4)
                    candidate["h"] = round(_clamp(panel["h"] * height_factor, 0.05, 1.0), 4)
                    candidate["x"] = round(_clamp(panel["x"] + dx, 0.0, 1.0 - candidate["w"]), 4)
                    candidate["y"] = round(_clamp(panel["y"] + dy, 0.0, 1.0 - candidate["h"]), 4)
                    cx0, cy0 = candidate["x"], candidate["y"]
                    cx1, cy1 = cx0 + candidate["w"], cy0 + candidate["h"]
                    if not all(
                        cx0 <= fx0 + 0.01 and cy0 <= fy0 + 0.01 and cx1 >= fx1 - 0.01 and cy1 >= fy1 - 0.01
                        for fx0, fy0, fx1, fy1 in face_bounds
                    ):
                        continue
                    if not allow_large:
                        if candidate["w"] * candidate["h"] > MAX_PANEL_AREA:
                            continue
                        if _edge_distance(candidate) > MAX_EDGE_DISTANCE:
                            continue
                        if _gameplay_strip_share(candidate) < MIN_GAMEPLAY_SHARE:
                            continue
                    score = _mean([_boundary_score(candidate, edge) for edge in usable])
                    if score > best_score:
                        best_panel, best_score = candidate, score
    if best_score >= max(MIN_PANEL_EDGE_GRADIENT, baseline * 1.12):
        return best_panel, best_score
    return panel, baseline


def _analyze_samples(
    samples: Sequence[FaceSample],
    *,
    width: int = 0,
    height: int = 0,
    method: str = "unknown",
    duration: float = 0.0,
    edge_maps: Sequence[Any] | None = None,
) -> FacecamDetection:
    """Classify a video from validated face tracks. Pure and deterministic."""

    total = len(samples)
    detection = FacecamDetection(
        width=max(0, int(width)),
        height=max(0, int(height)),
        method=method or "unknown",
        sampled_frames=total,
        duration=max(0.0, float(duration or 0.0)),
        analyzed_at=_now(),
    )
    if total == 0:
        detection.notes = ["No frames could be sampled for facecam detection."]
        return detection
    if method == "none":
        detection.notes = [
            "No face detector is available. Select the facecam region manually if this video has one."
        ]
        return detection

    min_score = MIN_HAAR_CONFIDENCE if "haar" in str(method).lower() else MIN_FACE_CONFIDENCE
    validated: list[FaceSample] = []
    for sample in samples:
        faces = [
            _as_face_tuple(face)
            for face in sample.faces
            if _face_is_plausible(face, width=detection.width, height=detection.height, method=method)
        ]
        validated.append(FaceSample(t=sample.t, faces=_dedupe_faces(faces)))

    tracks = _cluster_faces(validated)
    groups = _group_tracks(tracks)
    candidates: list[dict[str, Any]] = []
    edges = list(edge_maps or [])

    for group in groups:
        metrics = _group_metrics(group, total)
        if metrics["mean_score"] < min_score:
            continue
        if metrics["rate"] < MIN_DETECTION_RATE:
            continue
        if metrics["run"] < min(MIN_CONSECUTIVE_FRAMES, total):
            continue
        if metrics["spread"] > MAX_TRACK_SPREAD:
            continue
        if metrics["motion"] > MAX_TRACK_MOTION:
            continue

        faces = [face for track in group for face in track.faces]
        facecam_only = _is_facecam_only_face(faces)
        panel = _panel_from_faces(
            faces,
            metrics["spread"],
            width=detection.width,
            height=detection.height,
        )
        if not facecam_only:
            if panel["w"] * panel["h"] > MAX_PANEL_AREA:
                continue
            if _edge_distance(panel) > MAX_EDGE_DISTANCE:
                continue
            if _gameplay_strip_share(panel) < MIN_GAMEPLAY_SHARE:
                continue
        panel, edge_score = _refine_panel(
            panel,
            faces,
            edges,
            width=detection.width,
            height=detection.height,
            allow_large=facecam_only,
        )
        confidence = metrics["score"] * (0.92 + 0.08 * min(1.0, edge_score / 60.0))
        source_faces = [track.median_face for track in group]
        face_bounds = {
            "x": round(_median([face[0] - face[2] / 2 for face in source_faces]), 4),
            "y": round(_median([face[1] - face[3] / 2 for face in source_faces]), 4),
            "w": round(_median([face[2] for face in source_faces]), 4),
            "h": round(_median([face[3] for face in source_faces]), 4),
        }
        candidates.append(
            {
                "panel": panel,
                "confidence": _clamp(confidence, 0.0, 1.0),
                "rate": metrics["rate"],
                "run": int(metrics["run"]),
                "face": face_bounds,
                "edge_score": round(edge_score, 2),
                "facecam_only": facecam_only,
                "cx": _median([face[0] for face in source_faces]),
                "cy": _median([face[1] for face in source_faces]),
            }
        )

    if not candidates:
        detection.composition = "gameplay_only"
        detection.notes = [
            f"No face cam detected across {total} sampled frames; no region was selected."
        ]
        return detection

    candidates.sort(key=lambda item: item["confidence"], reverse=True)
    primary = candidates[0]
    region = primary["panel"]

    regions: list[dict[str, Any]] = []
    for candidate in candidates[:4]:
        regions.append(
            {
                **candidate["panel"],
                "confidence": round(candidate["confidence"], 4),
                "detection_rate": round(candidate["rate"], 4),
                "consecutive_frames": candidate["run"],
                "panel_evidence": candidate["edge_score"],
                "face": candidate["face"],
            }
        )

    multi = False
    if len(candidates) >= 2:
        second = candidates[1]
        separation = math.hypot(second["cx"] - primary["cx"], second["cy"] - primary["cy"])
        if (
            second["rate"] >= MIN_DETECTION_RATE * 0.8
            and separation >= 0.24
            and second["confidence"] >= primary["confidence"] * 0.55
        ):
            multi = True

    if primary["facecam_only"]:
        composition = "facecam_only"
        note = "A large, stable, centred human face fills the frame; treating this as a facecam-only video."
    elif multi:
        composition = "multi_region"
        note = "Multiple stable human-face regions detected; pick the one to keep as the facecam."
    else:
        composition = "gameplay_facecam"
        note = "A stable human face and its surrounding panel were detected inside the gameplay."

    detection.composition = composition
    detection.detected = True
    detection.region = region
    detection.regions = regions
    detection.confidence = round(primary["confidence"], 4)
    detection.detection_rate = round(primary["rate"], 4)
    detection.notes = [
        note,
        f"Face visible in {primary['rate'] * 100:.0f}% of {total} sampled frames "
        f"(longest run {primary['run']}, {method}).",
    ]
    if composition == "gameplay_facecam" and _gameplay_strip_share(region) < MIN_GAMEPLAY_SHARE:
        detection.notes.append(
            "The detected panel leaves almost no gameplay; the default keeps the existing reframe "
            "until you choose a layout manually."
        )
    return detection


def _timestamps(duration: float, count: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    count = max(1, count)
    start = duration * 0.03
    end = duration * 0.97
    if count == 1 or end <= start:
        return [duration / 2]
    step = (end - start) / (count - 1)
    return [start + step * index for index in range(count)]


def _rotate_frame(frame: Any, clockwise: bool) -> Any:
    if cv2 is None:  # pragma: no cover - guarded by caller
        return frame
    return cv2.rotate(
        frame,
        cv2.ROTATE_90_CLOCKWISE if clockwise else cv2.ROTATE_90_COUNTERCLOCKWISE,
    )


def _call_detector(detector: Any, image: Any) -> list[tuple[float, float, float, float, float]]:
    scored = getattr(detector, "detect_with_scores", None)
    if callable(scored):
        return [_as_face_tuple(face) for face in scored(image)]
    return [_as_face_tuple(face) for face in detector.detect(image)]


def _detect_scaled(
    detector: Any, image: Any, max_width: int = DETECT_WIDTH
) -> list[tuple[float, float, float, float, float]]:
    """Run the detector on an image downscaled to a bounded width."""
    height, width = image.shape[:2]
    detect_image = image
    if width > max_width:
        scale = max_width / float(width)
        detect_image = cv2.resize(
            image,
            (max_width, max(2, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return _call_detector(detector, detect_image)


def _detect_in_frame(
    detector: Any, frame: Any
) -> list[tuple[float, float, float, float, float]]:
    """Detect faces in a full frame and in overlapping quadrants.

    A single downscaled pass finds faces that occupy a large share of the frame,
    but a small webcam overlay can fall below the detector's minimum relative
    size. Re-running on overlapping tiles raises that share without assuming
    where the panel is. Duplicates are suppressed with score-aware NMS.
    """

    height, width = frame.shape[:2]
    faces = _detect_scaled(detector, frame)

    if width >= 480 and height >= 270:
        tile_w = max(2, int(round(width * TILE_COVERAGE)))
        tile_h = max(2, int(round(height * TILE_COVERAGE)))
        origins = (
            (0, 0),
            (width - tile_w, 0),
            (0, height - tile_h),
            (width - tile_w, height - tile_h),
        )
        for ox, oy in origins:
            tile = frame[oy : oy + tile_h, ox : ox + tile_w]
            if tile.size == 0:
                continue
            for cx, cy, face_w, face_h, score in _detect_scaled(detector, tile):
                faces.append(
                    (
                        (ox + cx * tile_w) / width,
                        (oy + cy * tile_h) / height,
                        face_w * tile_w / width,
                        face_h * tile_h / height,
                        score,
                    )
                )
    return _dedupe_faces(faces)


def detect_facecam(
    video_path: Path,
    *,
    width: int | None = None,
    height: int | None = None,
    duration: float | None = None,
    sample_frames: int = MAX_SAMPLE_FRAMES,
    detector_factory: Callable[[], Any] | None = None,
) -> FacecamDetection:
    """Sample a video and classify its facecam composition."""

    if cv2 is None:
        return FacecamDetection(
            composition="unknown",
            method="none",
            notes=["OpenCV is not installed; facecam detection is unavailable."],
            analyzed_at=_now(),
        )

    path = Path(video_path)
    if not path.exists():
        return FacecamDetection(
            composition="unknown",
            method="none",
            notes=["Source video is missing; facecam detection could not run."],
            analyzed_at=_now(),
        )

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        return FacecamDetection(
            composition="unknown",
            method="none",
            notes=["Could not open the video for facecam detection."],
            analyzed_at=_now(),
        )

    try:
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        video_duration = float(duration or 0.0)
        if video_duration <= 0 and fps > 0 and frame_count > 0:
            video_duration = frame_count / fps

        if detector_factory is None:
            try:
                detector = _Detector(full_range=True)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Face detector init failed: %s", exc)
                detector = None
        else:
            detector = detector_factory()

        method = getattr(detector, "method", "none") if detector is not None else "none"
        if detector is None or method == "none":
            return FacecamDetection(
                composition="unknown",
                method="none",
                width=int(width or 0),
                height=int(height or 0),
                duration=video_duration,
                notes=["No face detector is available; select the facecam region manually."],
                analyzed_at=_now(),
            )
        model_label = str(getattr(detector, "model", "unknown"))
        method_label = f"{method}/{model_label}" if model_label != "unknown" else method

        expected_width = int(width or 0)
        expected_height = int(height or 0)
        budget = max(MIN_SAMPLE_FRAMES, min(int(sample_frames or MAX_SAMPLE_FRAMES), 80))
        initial_count = min(INITIAL_SAMPLE_FRAMES, budget)
        extra_count = budget - initial_count
        if video_duration <= 0:
            step = max(1, frame_count // initial_count) if frame_count else 1
            timestamps: list[float] = []
            index = 0
            while len(timestamps) < initial_count and (not frame_count or index < frame_count):
                timestamps.append(float(index) / max(1.0, fps or 30.0))
                index += step
        else:
            timestamps = _timestamps(video_duration, initial_count)

        entries: list[tuple[float, FaceSample, Any]] = []
        frame_cache: dict[bytes, tuple[list[tuple[float, float, float, float, float]], Any]] = {}
        rotation_choice: bool | None = None
        effective_width = expected_width
        effective_height = expected_height

        def sample_at(timestamp: float) -> tuple[FaceSample, Any] | None:
            nonlocal rotation_choice, effective_width, effective_height
            capture.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp) * 1000.0)
            ok, frame = capture.read()
            if not ok or frame is None:
                return None
            frame_height, frame_width = frame.shape[:2]
            swapped = (
                expected_width > 0
                and expected_height > 0
                and frame_width == expected_height
                and frame_height == expected_width
                and frame_width != expected_width
            )
            if swapped:
                if rotation_choice is None:
                    rotation_choice = _choose_rotation(detector, frame)
                frame = _rotate_frame(frame, rotation_choice)
                frame_height, frame_width = frame.shape[:2]
            if not effective_width or not effective_height:
                effective_width, effective_height = frame_width, frame_height

            key = hashlib.blake2b(frame.tobytes(), digest_size=16).digest()
            cached = frame_cache.get(key)
            if cached is None:
                try:
                    faces = _detect_in_frame(detector, frame)
                except Exception as exc:  # pragma: no cover - detector specific
                    logger.warning("Face detection failed on a sample: %s", exc)
                    faces = []
                faces = [face for face in faces if face[2] >= MIN_FACE_WIDTH_FLOOR]
                faces.sort(key=_face_rank, reverse=True)
                cached = (faces[:MAX_FACES_PER_FRAME], _edge_map(frame))
                frame_cache[key] = cached
            return FaceSample(t=round(timestamp, 3), faces=list(cached[0])), cached[1]

        for timestamp in timestamps:
            sampled = sample_at(timestamp)
            if sampled is not None:
                entries.append((timestamp, sampled[0], sampled[1]))
        samples = [entry[1] for entry in entries]
        edge_maps = [entry[2] for entry in entries]

        # Adaptive refinement: if the uniform pass saw a few faces but could not
        # establish a confident track, sample the midpoints around those frames.
        adaptive_added = 0
        if extra_count and samples and any(sample.faces for sample in samples):
            preliminary = _analyze_samples(
                samples,
                width=effective_width,
                height=effective_height,
                method=method,
                duration=video_duration,
                edge_maps=edge_maps,
            )
            if not preliminary.detected or preliminary.confidence < 0.72:
                face_positions = {
                    index for index, entry in enumerate(entries) if entry[1].faces
                }
                midpoints = [
                    (entries[index][0] + entries[index + 1][0]) / 2.0
                    for index in range(len(entries) - 1)
                    if index in face_positions or index + 1 in face_positions
                ]
                for timestamp in midpoints[:extra_count]:
                    sampled = sample_at(timestamp)
                    if sampled is not None:
                        entries.append((timestamp, sampled[0], sampled[1]))
                        adaptive_added += 1
            entries.sort(key=lambda entry: entry[0])
            samples = [entry[1] for entry in entries]
            edge_maps = [entry[2] for entry in entries]

        detection = _analyze_samples(
            samples,
            width=effective_width,
            height=effective_height,
            method=method,
            duration=video_duration,
            edge_maps=edge_maps,
        )
        if not samples:
            detection.notes = ["No frames could be decoded; select the facecam region manually."]
        else:
            detection.method = method_label
            detection.notes.append(
                f"Sampled {len(samples)} frames ({adaptive_added} adaptive), {len(frame_cache)} unique."
            )
        return detection
    finally:
        capture.release()


MIN_FACE_WIDTH_FLOOR = MIN_FACE_PIXELS / 1920.0


def _choose_rotation(detector: Any, frame: Any) -> bool:
    """Pick the rotation that yields the larger face on the first usable frame."""

    best_clockwise = True
    best_area = -1.0
    for clockwise in (True, False):
        try:
            candidate = _rotate_frame(frame, clockwise)
            faces = _call_detector(detector, candidate)
        except Exception:  # pragma: no cover - detector specific
            continue
        area = max((face[2] * face[3] for face in faces), default=0.0)
        if area > best_area:
            best_area = area
            best_clockwise = clockwise
    return best_clockwise


# ---------------------------------------------------------------------------
# Project-level cache helpers
# ---------------------------------------------------------------------------


def detection_is_fresh(state: dict[str, Any], fingerprint: str) -> bool:
    detection = state.get("detection") or {}
    return bool(
        detection
        and state.get("fingerprint") == fingerprint
        and state.get("detector_signature") == _current_detector_signature()
        and detection.get("version") == DETECTOR_VERSION
    )


def ensure_detection(project: Any, *, force: bool = False) -> dict[str, Any]:
    """Return the cached facecam state for a project, detecting when stale.

    The caller persists the returned dict on ``project.facecam_json``.
    """

    state = dict(getattr(project, "facecam_json", None) or {})
    path = Path(getattr(project, "source_path", None) or "")
    if not path.exists():
        state.setdefault("selection", {})
        state.setdefault(
            "detection",
            FacecamDetection(
                composition="unknown",
                method="none",
                notes=["Source video is missing; facecam detection could not run."],
                analyzed_at=_now(),
            ).to_dict(),
        )
        state["fingerprint"] = ""
        state["detector_signature"] = _current_detector_signature()
        return state

    fingerprint = source_fingerprint(path)
    if not force and detection_is_fresh(state, fingerprint):
        state.setdefault("selection", {})
        return state

    detection = detect_facecam(
        path,
        width=getattr(project, "width", None),
        height=getattr(project, "height", None),
        duration=getattr(project, "duration", None),
    )
    state["fingerprint"] = fingerprint
    state["detector_signature"] = _current_detector_signature()
    state["detection"] = detection.to_dict()
    state["detector_version"] = DETECTOR_VERSION
    state["detected_at"] = _now()
    state.setdefault("selection", {})
    return state


def _detection_is_reliable(detection: Mapping[str, Any] | None) -> bool:
    """Guard automatic layouts against weak or stale detection evidence."""

    if not detection or not detection.get("detected"):
        return False
    version = str(detection.get("version") or "")
    if version and version != DETECTOR_VERSION:
        return False
    if str(detection.get("composition") or "unknown") not in COMPOSITIONS:
        return False
    try:
        confidence = float(detection.get("confidence") or 0.0)
        rate = float(detection.get("detection_rate") or 0.0)
    except (TypeError, ValueError):
        return False
    return confidence >= MIN_AUTO_CONFIDENCE and rate >= MIN_DETECTION_RATE * 0.8


def default_selection(detection: dict[str, Any] | None) -> dict[str, Any]:
    """Default layout choice for a detection result.

    Gameplay-only videos keep the existing workflow (``off``) unless the user
    explicitly selects a region; that guarantees no regression for non-gaming
    content.
    """

    detection = detection or {}
    composition = str(detection.get("composition") or "unknown")
    reliable = _detection_is_reliable(detection)
    region = None
    if reliable and isinstance(detection.get("region"), dict):
        region = detection["region"]

    if composition in ("gameplay_facecam", "multi_region", "facecam_only") and region:
        layout = "gameplay_facecam" if composition == "multi_region" else composition
        if composition != "facecam_only" and _gameplay_strip_share(region) < MIN_GAMEPLAY_SHARE:
            layout = "off"
    else:
        layout = "off"

    return {
        "layout": layout,
        "region": region,
        "position": default_position(region) if region else "top-right",
        "scale": 1.0,
        "custom": None,
        "source": "auto",
        "updated_at": _now(),
    }


def resolve_selection(state: dict[str, Any]) -> dict[str, Any]:
    """Merge a stored selection with the detection defaults."""

    detection = state.get("detection") or {}
    defaults = default_selection(detection)
    selection = {**defaults, **(state.get("selection") or {})}
    if selection.get("layout") == "auto":
        selection["layout"] = defaults.get("layout") or "off"
    if selection.get("layout") not in (*FACE_CAM_LAYOUTS, "off"):
        selection["layout"] = "off"
    if selection.get("region") is None:
        selection["region"] = detection.get("region")
    if not selection.get("position") or selection.get("position") == "auto":
        selection["position"] = default_position(selection.get("region"))
    try:
        selection["scale"] = _clamp(float(selection.get("scale", 1.0)), 0.4, 2.0)
    except (TypeError, ValueError):
        selection["scale"] = 1.0
    return selection


def _as_mapping(value: Any) -> dict[str, Any] | None:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return dict(value) if isinstance(value, Mapping) else None


def _selection_is_manual(selection: Mapping[str, Any], detection: Mapping[str, Any]) -> bool:
    source = str(selection.get("source") or "")
    if source == "manual":
        return True
    if source:
        return False
    # Legacy selections without a source field were written by an explicit PATCH.
    return bool(
        selection.get("region")
        and str(selection.get("layout") or "") in FACE_CAM_LAYOUTS
        and selection.get("region") != detection.get("region")
    )


def resolve_render_plan(
    settings_dict: Mapping[str, Any] | None,
    state: Mapping[str, Any] | None,
    *,
    source_width: int,
    source_height: int,
    canvas_width: int,
    canvas_height: int,
) -> dict[str, Any] | None:
    """Resolve render settings + cached project state into a concrete plan.

    Render settings win over the project selection; ``auto`` means "inherit the
    project's choice, then fall back to what detection found". A detected
    region is only used when it has enough face evidence, so an auto-process
    preset cannot force a false-positive layout onto a render.
    """

    settings_dict = dict(settings_dict or {})
    state = dict(state or {})
    # Auto-process presets carry an explicit master switch. Manual project
    # renders omit it, so only a deliberate False disables a detected layout.
    if settings_dict.get("facecam_enabled") is False:
        return None
    detection = state.get("detection") or {}
    selection = resolve_selection(state) if state else {}

    layout = str(settings_dict.get("facecam_layout") or "auto")
    if layout == "auto":
        layout = str(selection.get("layout") or "auto")
    if layout == "auto":
        layout = str(default_selection(detection).get("layout") or "off")
    if layout not in FACE_CAM_LAYOUTS:
        return None

    explicit_region = _as_mapping(settings_dict.get("facecam_region"))
    manual_selection = _selection_is_manual(selection, detection)
    selected_region = _as_mapping(selection.get("region")) if manual_selection else None
    detected_region = _as_mapping(detection.get("region"))
    region = explicit_region or selected_region or detected_region
    if not region:
        return None
    if region is detected_region and not _detection_is_reliable(detection):
        return None

    position = str(settings_dict.get("facecam_position") or "auto")
    if position == "auto":
        position = str(selection.get("position") or "auto")
    if position == "auto":
        position = default_position(region)

    raw_scale = settings_dict.get("facecam_scale")
    if raw_scale is None:
        raw_scale = selection.get("scale", 1.0)
    try:
        scale = float(raw_scale or 1.0)
    except (TypeError, ValueError):
        scale = 1.0
    custom = _as_mapping(settings_dict.get("facecam_custom")) or _as_mapping(selection.get("custom"))

    plans = plan_layouts(
        source_width=source_width,
        source_height=source_height,
        facecam_region=region,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        position=position,
        scale=scale,
        custom=custom,
    )
    plan = plans.get(layout)
    if not plan or not plan.get("available", False):
        return None
    return plan
