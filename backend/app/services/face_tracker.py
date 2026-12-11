"""Face-aware reframing analysis.

Samples frames inside a clip, detects faces (MediaPipe when available, OpenCV
Haar cascade otherwise), clusters horizontal positions into speakers, and
produces smoothed crop keyframes. Falls back to a safe centre crop when no face
is found — never to a blind centre crop when a subject *is* trackable.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.logging import get_logger

logger = get_logger("services.face_tracker")

try:  # pragma: no cover - optional dependency
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    np = None  # type: ignore

_MEDIAPIPE_AVAILABLE = False
try:  # pragma: no cover - optional dependency
    import mediapipe as mp  # type: ignore

    _MEDIAPIPE_AVAILABLE = True
except Exception:
    mp = None  # type: ignore

try:  # MediaPipe Tasks (new API, needs a .tflite model on disk)
    from mediapipe.tasks import python as mp_python  # type: ignore
    from mediapipe.tasks.python import vision as mp_vision  # type: ignore

    _MEDIAPIPE_TASKS = True
except Exception:  # pragma: no cover
    mp_python = None  # type: ignore
    mp_vision = None  # type: ignore
    _MEDIAPIPE_TASKS = False

FACE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_detector/"
    "blaze_face_short_range/float16/1/blaze_face_short_range.tflite"
)
FACE_MODEL_NAME = "blaze_face_short_range.tflite"
# Full-range BlazeFace is slower but detects small, distant faces (typical of a
# corner facecam in a 1080p gameplay frame) far more reliably than short-range.
FULL_RANGE_FACE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_detector/"
    "blaze_face_full_range/float16/1/blaze_face_full_range.tflite"
)
FULL_RANGE_FACE_MODEL_NAME = "blaze_face_full_range.tflite"


def ensure_face_model(models_dir: Path, *, full_range: bool = False) -> Path | None:
    """Return a local MediaPipe face model path, downloading it once if needed."""
    name = FULL_RANGE_FACE_MODEL_NAME if full_range else FACE_MODEL_NAME
    url = FULL_RANGE_FACE_MODEL_URL if full_range else FACE_MODEL_URL
    path = models_dir / name
    if path.exists() and path.stat().st_size > 100_000:
        return path
    try:
        import httpx

        models_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Downloading MediaPipe %s face model (one-time)", name)
        response = httpx.get(url, timeout=30.0, follow_redirects=True)
        response.raise_for_status()
        path.write_bytes(response.content)
        if path.stat().st_size < 100_000:
            path.unlink(missing_ok=True)
            return None
        return path
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning("Could not download MediaPipe face model %s: %s", name, exc)
        return None


def detector_signature(models_dir: Path | None = None) -> str:
    """Fingerprint the available face-detection backends for cache invalidation."""
    parts = [
        getattr(cv2, "__version__", "none"),
        "tasks" if _MEDIAPIPE_TASKS else "no-tasks",
        "legacy" if _MEDIAPIPE_AVAILABLE else "no-legacy",
    ]
    if models_dir is not None:
        for name in (FACE_MODEL_NAME, FULL_RANGE_FACE_MODEL_NAME):
            path = models_dir / name
            try:
                stat = path.stat()
                parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
            except OSError:
                parts.append(f"{name}:missing")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


@dataclass
class FaceSample:
    t: float
    faces: list[tuple[float, float, float, float]]  # (x_center, y_center, w, h) normalized


@dataclass(frozen=True)
class ScoredFace:
    """A face box plus the detector's own confidence for that detection."""

    x: float
    y: float
    w: float
    h: float
    score: float = 0.75

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x, self.y, self.w, self.h)


@dataclass
class ReframePlan:
    layout: str  # single | split | center
    focus_keyframes: list[tuple[float, float]] = field(default_factory=list)
    speaker_x: list[float] = field(default_factory=list)
    detection_rate: float = 0.0
    sampled_frames: int = 0
    notes: list[str] = field(default_factory=list)
    method: str = "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout": self.layout,
            "focus_keyframes": [[round(t, 3), round(x, 4)] for t, x in self.focus_keyframes],
            "speaker_x": [round(x, 4) for x in self.speaker_x],
            "detection_rate": round(self.detection_rate, 3),
            "sampled_frames": self.sampled_frames,
            "notes": self.notes,
            "method": self.method,
        }


class _Detector:
    """Dedicated face detector with confidence scores.

    Reframe keeps the short-range model (fast, close-up speakers). Facecam
    analysis opts into the full-range model because embedded webcams are small
    relative to the gameplay frame.
    """

    def __init__(self, *, full_range: bool = False):
        self.method = "none"
        self.model = "full_range" if full_range else "short_range"
        self.min_confidence = 0.35 if full_range else 0.45
        self._tasks_detector = None
        self._mp_detector = None
        self._haar = None
        if _MEDIAPIPE_TASKS:
            try:
                from app.config import settings

                model_path = ensure_face_model(
                    settings.storage_path / "models", full_range=full_range
                )
                if model_path is not None:
                    options = mp_vision.FaceDetectorOptions(
                        base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                        running_mode=mp_vision.RunningMode.IMAGE,
                        min_detection_confidence=self.min_confidence,
                    )
                    self._tasks_detector = mp_vision.FaceDetector.create_from_options(options)
                    self.method = "mediapipe"
            except Exception as exc:  # pragma: no cover
                logger.warning("MediaPipe Tasks init failed, trying legacy/Haar: %s", exc)
        if self._tasks_detector is None and _MEDIAPIPE_AVAILABLE and hasattr(mp, "solutions"):
            try:
                self._mp_detector = mp.solutions.face_detection.FaceDetection(
                    model_selection=0 if full_range else 1,
                    min_detection_confidence=self.min_confidence,
                )
                self.method = "mediapipe"
            except Exception as exc:  # pragma: no cover
                logger.warning("MediaPipe legacy init failed, falling back to Haar: %s", exc)
        if self._tasks_detector is None and self._mp_detector is None and cv2 is not None:
            try:
                cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
                self._haar = cv2.CascadeClassifier(cascade_path)
                if not self._haar.empty():
                    self.method = "haar"
                    # Haar has no calibrated confidence; downstream validation
                    # applies a stricter threshold for this weaker backend.
                    self.min_confidence = 0.68
            except Exception as exc:  # pragma: no cover
                logger.warning("Haar cascade init failed: %s", exc)

    @staticmethod
    def _score(value: Any, default: float = 0.75) -> float:
        try:
            score = float(value)
        except (TypeError, ValueError):
            return default
        if abs(score) > 1.5:  # Haar reject weights are unbounded; map via sigmoid.
            return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, score))))
        return max(0.0, min(1.0, score))

    def detect_with_scores(self, frame_bgr) -> list[ScoredFace]:
        """Run face detection and retain the per-detection confidence."""
        height, width = frame_bgr.shape[:2]
        faces: list[ScoredFace] = []
        if self._tasks_detector is not None:
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = self._tasks_detector.detect(image)
            for det in result.detections or []:
                box = det.bounding_box
                categories = getattr(det, "categories", None)
                raw_score = getattr(det, "score", None)
                if not raw_score and categories:
                    raw_score = getattr(categories[0], "score", None)
                faces.append(
                    ScoredFace(
                        x=max(0.0, min(1.0, (box.origin_x + box.width / 2) / width)),
                        y=max(0.0, min(1.0, (box.origin_y + box.height / 2) / height)),
                        w=max(0.0, min(1.0, box.width / width)),
                        h=max(0.0, min(1.0, box.height / height)),
                        score=self._score(raw_score),
                    )
                )
            return faces
        if self._mp_detector is not None:
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            result = self._mp_detector.process(rgb)
            for det in result.detections or []:
                box = det.location_data.relative_bounding_box
                faces.append(
                    ScoredFace(
                        x=max(0.0, min(1.0, box.xmin + box.width / 2)),
                        y=max(0.0, min(1.0, box.ymin + box.height / 2)),
                        w=max(0.0, min(1.0, box.width)),
                        h=max(0.0, min(1.0, box.height)),
                        score=self._score(getattr(det, "score", None)),
                    )
                )
            return faces
        if self._haar is not None:
            gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
            weights: Any = None
            try:
                detected, _levels, weights = self._haar.detectMultiScale(
                    gray,
                    scaleFactor=1.12,
                    minNeighbors=5,
                    minSize=(40, 40),
                    outputRejectLevels=True,
                )
            except Exception:  # pragma: no cover - OpenCV build dependent
                detected = self._haar.detectMultiScale(
                    gray, scaleFactor=1.12, minNeighbors=5, minSize=(40, 40)
                )
            for index, (x, y, w, h) in enumerate(detected):
                raw_score = weights[index] if weights is not None and index < len(weights) else None
                faces.append(
                    ScoredFace(
                        x=(x + w / 2) / width,
                        y=(y + h / 2) / height,
                        w=w / width,
                        h=h / height,
                        score=self._score(raw_score, default=0.68),
                    )
                )
            return faces
        return []

    def detect(self, frame_bgr) -> list[tuple[float, float, float, float]]:
        """Backward-compatible four-tuple view used by reframe analysis."""
        return [face.as_tuple() for face in self.detect_with_scores(frame_bgr)]


def _median(values: list[float]) -> float:
    if not values:
        return 0.5
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _smooth(values: list[float], window: int = 3) -> list[float]:
    if len(values) <= 2:
        return values
    result = []
    for i in range(len(values)):
        lo = max(0, i - window // 2)
        hi = min(len(values), i + window // 2 + 1)
        result.append(_median(values[lo:hi]))
    return result


def _cluster_speakers(xs: list[float]) -> list[float]:
    """1-D 2-means with a separation check. Returns 1 or 2 centres."""
    if len(xs) < 8:
        return [_median(xs)]
    ordered = sorted(xs)
    best_gap = 0.0
    split_at = 0
    for i in range(4, len(ordered) - 4):
        gap = ordered[i] - ordered[i - 1]
        if gap > best_gap:
            best_gap = gap
            split_at = i
    if best_gap < 0.20:
        return [_median(xs)]
    left = ordered[:split_at]
    right = ordered[split_at:]
    if len(left) < 6 or len(right) < 6:
        return [_median(xs)]
    a, b = _median(left), _median(right)
    if abs(a - b) < 0.20:
        return [_median(xs)]
    return [a, b]


def analyze_reframe(
    video_path: Path,
    *,
    start: float,
    end: float,
    sample_fps: float = 1.5,
    mode: str = "auto",
    manual_focus_x: float | None = None,
) -> ReframePlan:
    """Analyse a clip window and return crop keyframes."""
    if mode == "center" or cv2 is None:
        return ReframePlan(layout="center", notes=["Centre crop requested or OpenCV unavailable."], method="none")

    if manual_focus_x is not None:
        return ReframePlan(
            layout="single",
            focus_keyframes=[(0.0, float(manual_focus_x))],
            speaker_x=[float(manual_focus_x)],
            detection_rate=1.0,
            notes=["Manual focal point applied."],
            method="manual",
        )

    detector = _Detector()
    if detector.method == "none":
        return ReframePlan(layout="center", notes=["No face detector available; centre crop used."], method="none")

    duration = max(0.1, end - start)
    step = 1.0 / max(sample_fps, 0.1)
    timestamps = []
    t = 0.0
    while t < duration:
        timestamps.append(t)
        t += step
    if not timestamps:
        timestamps = [0.0]

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        return ReframePlan(layout="center", notes=["Could not open video for face analysis."], method="none")

    samples: list[FaceSample] = []
    try:
        for rel_t in timestamps:
            capture.set(cv2.CAP_PROP_POS_MSEC, (start + rel_t) * 1000.0)
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            height, width = frame.shape[:2]
            if width > 720:
                scale = 720.0 / width
                frame = cv2.resize(frame, (720, max(2, int(height * scale))))
            faces = detector.detect(frame)
            # Keep faces that are at least 3% of the frame width.
            faces = [f for f in faces if f[2] >= 0.03]
            faces.sort(key=lambda f: f[2] * f[3], reverse=True)
            samples.append(FaceSample(t=rel_t, faces=faces[:4]))
    finally:
        capture.release()

    if not samples:
        return ReframePlan(layout="center", notes=["No frames could be sampled."], method=detector.method)

    frames_with_face = [s for s in samples if s.faces]
    detection_rate = len(frames_with_face) / len(samples)
    if detection_rate < 0.12:
        return ReframePlan(
            layout="center",
            detection_rate=detection_rate,
            sampled_frames=len(samples),
            notes=[f"Faces detected in only {detection_rate * 100:.0f}% of frames; centre crop used."],
            method=detector.method,
        )

    primary_xs = [s.faces[0][0] for s in frames_with_face]
    two_face_frames = sum(1 for s in samples if len(s.faces) >= 2)
    two_face_ratio = two_face_frames / len(samples)
    speakers = _cluster_speakers(primary_xs)

    layout = "single"
    if mode == "split":
        layout = "split" if len(speakers) >= 2 else "single"
    elif mode == "auto" and len(speakers) >= 2 and two_face_ratio > 0.25:
        layout = "split"

    if layout == "split" and len(speakers) >= 2:
        # Each panel follows the speaker whose face is on that side.
        keyframes: list[tuple[float, float]] = []
        for sample in samples:
            if not sample.faces:
                continue
            x = _nearest_face_x(sample.faces, speakers[0]) if sample.faces[0][0] < _median(speakers) else _nearest_face_x(sample.faces, speakers[1])
            keyframes.append((sample.t, x))
        if len(keyframes) < 4:
            layout = "single"
        else:
            smoothed = _reduce_keyframes(keyframes)
            return ReframePlan(
                layout="split",
                focus_keyframes=smoothed,
                speaker_x=speakers,
                detection_rate=detection_rate,
                sampled_frames=len(samples),
                notes=["Two speakers detected; stacked split layout."],
                method=detector.method,
            )

    # Single-speaker tracking: use the largest face, smoothed, reduced to keyframes.
    keyframes = [(s.t, s.faces[0][0]) for s in frames_with_face]
    smoothed = _reduce_keyframes(keyframes)
    if not smoothed:
        return ReframePlan(layout="center", detection_rate=detection_rate, method=detector.method)

    return ReframePlan(
        layout="single",
        focus_keyframes=smoothed,
        speaker_x=speakers,
        detection_rate=detection_rate,
        sampled_frames=len(samples),
        notes=[f"Tracked subject in {detection_rate * 100:.0f}% of sampled frames ({detector.method})."],
        method=detector.method,
    )


def _nearest_face_x(faces: list[tuple[float, float, float, float]], target: float) -> float:
    return min(faces, key=lambda f: abs(f[0] - target))[0]


def _reduce_keyframes(keyframes: list[tuple[float, float]], max_points: int = 24) -> list[tuple[float, float]]:
    if not keyframes:
        return []
    keyframes = sorted(keyframes, key=lambda k: k[0])
    xs = _smooth([x for _, x in keyframes], window=5)
    merged = [(t, x) for (t, _), x in zip(keyframes, xs)]
    if len(merged) <= max_points:
        return merged
    step = (len(merged) - 1) / (max_points - 1)
    picked = [merged[round(i * step)] for i in range(max_points)]
    picked[0] = (merged[0][0], picked[0][1])
    picked[-1] = (merged[-1][0], picked[-1][1])
    return picked


def piecewise_linear_expr(keyframes: list[tuple[float, float]], *, clamp_low: float, clamp_high: float) -> str:
    """Build an FFmpeg expression interpolating x over time.

    All coordinates are in pixels. The expression is clamped to the valid crop
    range so the filter never samples outside the frame.
    """
    if not keyframes:
        centre = (clamp_low + clamp_high) / 2
        return f"{centre:.2f}"
    points = sorted(keyframes, key=lambda k: k[0])
    if len(points) == 1:
        value = max(clamp_low, min(clamp_high, points[0][1]))
        return f"{value:.2f}"

    expr = f"{max(clamp_low, min(clamp_high, points[-1][1])):.2f}"
    for i in range(len(points) - 1, 0, -1):
        t0, x0 = points[i - 1]
        t1, x1 = points[i]
        x0c = max(clamp_low, min(clamp_high, x0))
        x1c = max(clamp_low, min(clamp_high, x1))
        dt = max(0.001, t1 - t0)
        segment = f"{x0c:.2f}+({x1c - x0c:.2f})*(t-{t0:.3f})/{dt:.3f}"
        expr = f"if(lt(t,{t1:.3f}),{segment},{expr})"
    return f"max({clamp_low:.2f},min({clamp_high:.2f},{expr}))"


def estimate_two_speaker_confidence(plan: ReframePlan) -> float:
    return plan.detection_rate * (1.0 if len(plan.speaker_x) >= 2 else 0.5)
