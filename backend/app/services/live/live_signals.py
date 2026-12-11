"""Audio/visual signal sampling for finalized live segments.

The sampler intentionally analyzes only complete rolling-buffer segments and
caches each result by path + size + mtime. A reconnect or a slow chat monitor
therefore never causes the same footage to be decoded twice.
"""

from __future__ import annotations

import math
import os
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from app.config import settings
from app.core.logging import get_logger
from app.services.live.rolling_buffer import RollingBufferManager, Segment

logger = get_logger("services.live.signals")


@dataclass
class _SegmentFeatures:
    audio_energy: float = 0.0
    audio_peak: float = 0.0
    voice_activity: float = 0.0
    speech_activity: float = 0.0
    visual_activity: float = 0.0
    scene_change: float = 0.0
    context_shift: float = 0.0
    has_audio: bool = False
    has_video: bool = False


@dataclass
class _CacheEntry:
    features: _SegmentFeatures


class LiveSignalSampler:
    """Produce normalized 0..1 signals from the newest finalized segments."""

    def __init__(
        self,
        buffer: RollingBufferManager,
        *,
        max_cache_size: int | None = None,
    ) -> None:
        self.buffer = buffer
        self.max_cache_size = max(32, int(max_cache_size or settings.live_media_cache_size))
        self._cache: OrderedDict[tuple[str, int, int], _CacheEntry] = OrderedDict()
        self._lock = threading.RLock()
        self._baseline = {
            "rms": 0.025,
            "peak": 0.35,
            "voice": 0.12,
            "visual": 0.06,
        }
        self._context: np.ndarray | None = None
        self._last_segment_end: float | None = None
        self._analyzed = 0
        self._audio_segments = 0
        self._video_segments = 0
        self._last_signals: dict[str, float] = {}

    def collect(self) -> dict[str, float]:
        """Analyze any newly finalized segments and return current signals."""

        try:
            segments = self.buffer.segments(complete_only=True)
        except Exception:
            logger.debug("Could not read finalized live segments", exc_info=True)
            return dict(self._last_signals)

        if not segments:
            return {}

        segments = sorted(segments, key=lambda segment: (segment.end, segment.start))
        latest_end = segments[-1].end
        if self._last_segment_end is not None:
            # Keep a small tail so a segment finalized slightly out of order is
            # still considered, while avoiding re-checking the whole buffer.
            segments = [s for s in segments if s.end > self._last_segment_end - 0.5]

        combined: dict[str, float] = {}
        processed = False
        for segment in segments[-6:]:
            try:
                features = self._features_for(segment)
            except Exception:
                logger.debug("Live signal extraction failed for %s", segment.path, exc_info=True)
                continue
            processed = True
            signals = self._update_state(features)
            for name, value in signals.items():
                combined[name] = max(combined.get(name, 0.0), value)
            self._last_segment_end = max(self._last_segment_end or segment.end, segment.end)

        if processed:
            self._last_signals = combined
        return dict(self._last_signals)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "segments_analyzed": self._analyzed,
                "audio_segments": self._audio_segments,
                "video_segments": self._video_segments,
                "last_signals": dict(self._last_signals),
                "last_segment_end": self._last_segment_end,
                "cache_entries": len(self._cache),
            }

    # -- internals ------------------------------------------------------

    def _features_for(self, segment: Segment) -> _SegmentFeatures:
        try:
            stat = segment.path.stat()
            key = (str(segment.path), stat.st_size, stat.st_mtime_ns)
        except OSError:
            return _SegmentFeatures()

        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached.features

        features = _SegmentFeatures()
        features.has_audio, audio = self._extract_audio(segment.path)
        features.has_video, visual = self._extract_visual(segment.path)
        if features.has_audio and audio is not None:
            features.audio_energy, features.audio_peak, features.voice_activity, features.speech_activity = audio
        if features.has_video and visual is not None:
            features.visual_activity, features.scene_change = visual

        with self._lock:
            self._cache[key] = _CacheEntry(features=features)
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_cache_size:
                self._cache.popitem(last=False)
            self._analyzed += 1
            if features.has_audio:
                self._audio_segments += 1
            if features.has_video:
                self._video_segments += 1
        return features

    @staticmethod
    def _extract_audio(path: Path) -> tuple[bool, tuple[float, float, float, float] | None]:
        args = [
            settings.ffmpeg_binary,
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(path),
            "-map", "0:a:0?", "-vn", "-ac", "1", "-ar", "16000",
            "-f", "s16le", "-",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            result = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=12,
                creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            return False, None
        if result.returncode != 0 or len(result.stdout) < 2048:
            return False, None
        audio = np.frombuffer(result.stdout, dtype="<i2").astype(np.float32) / 32768.0
        if audio.size < 2048:
            return False, None

        frame, hop = 1024, 512
        if audio.size < frame:
            windows = np.zeros((1, frame), dtype=np.float32)
            windows[0, : audio.size] = audio[:frame]
        else:
            count = 1 + (audio.size - frame) // hop
            windows = np.lib.stride_tricks.sliding_window_view(audio, frame)[::hop][:count]

        rms = np.sqrt(np.mean(windows * windows, axis=1) + 1e-12)
        signs = np.sign(windows)
        zcr = np.mean(np.abs(np.diff(signs, axis=1)) > 0, axis=1) / 2.0
        spectrum = np.abs(
            np.fft.rfft(windows * np.hanning(frame).astype(np.float32), n=2048, axis=1)
        )
        frequencies = np.fft.rfftfreq(2048, 1.0 / 16000.0)
        voice_band = (frequencies >= 250.0) & (frequencies <= 3400.0)
        total = spectrum.sum(axis=1) + 1e-9
        band_ratio = spectrum[:, voice_band].sum(axis=1) / total
        active = (rms > 0.006) & (zcr < 0.45) & (band_ratio > 0.22) & (band_ratio < 0.99)

        peak = float(np.max(np.abs(audio)))
        return True, (
            float(np.mean(rms)),
            peak,
            float(np.mean(active)),
            float(np.mean(active) * min(1.0, float(np.mean(rms)) / 0.05)),
        )

    @staticmethod
    def _extract_visual(path: Path) -> tuple[bool, tuple[float, float] | None]:
        try:
            import cv2
        except ImportError:  # pragma: no cover - opencv is a declared dependency
            return False, None

        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            capture.release()
            return False, None

        previous: np.ndarray | None = None
        diffs: list[float] = []
        try:
            try:
                capture.set(cv2.CAP_PROP_FRAME_WIDTH, 160)
                capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 90)
            except Exception:
                pass
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            stride = max(1, int(round(fps / 5.0))) if fps > 0 else 1
            for index in range(90):
                ok, frame = capture.read()
                if not ok or frame is None:
                    break
                if stride > 1 and index % stride:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
                if previous is not None:
                    diffs.append(float(np.mean(cv2.absdiff(gray, previous))) / 255.0)
                previous = gray
        finally:
            capture.release()

        if not diffs:
            return False, None
        motion = float(np.mean(diffs))
        scene = float(np.max(diffs))
        return True, (min(1.0, motion / 0.08), min(1.0, scene / 0.28))

    def _update_state(self, features: _SegmentFeatures) -> dict[str, float]:
        with self._lock:
            baseline = self._baseline
            audio_energy = _unit(features.audio_energy / max(baseline["rms"] * 2.2, 0.035))
            audio_peak = _unit(features.audio_peak / max(baseline["peak"] * 1.9, 0.28))
            voice = _unit(features.voice_activity * 1.5)
            speech = _unit(features.speech_activity * 1.6)
            visual = _unit(features.visual_activity)
            scene = _unit(features.scene_change * 0.9)

            vector = np.array(
                [audio_energy, voice, visual, scene], dtype=np.float32
            )
            if self._context is None:
                shift = 0.0
                self._context = vector * 0.35
            else:
                delta = float(np.linalg.norm(vector - self._context))
                shift = _unit(delta / 1.2)
                self._context = 0.82 * self._context + 0.18 * vector

            baseline["rms"] = max(0.012, 0.85 * baseline["rms"] + 0.15 * features.audio_energy)
            baseline["peak"] = max(0.12, 0.85 * baseline["peak"] + 0.15 * features.audio_peak)
            baseline["voice"] = max(0.03, 0.85 * baseline["voice"] + 0.15 * features.voice_activity)
            baseline["visual"] = max(0.02, 0.85 * baseline["visual"] + 0.15 * features.visual_activity)

            return {
                "audio_energy": audio_energy,
                "audio_peak": audio_peak,
                "voice_activity": voice,
                "speech_activity": speech,
                "visual_activity": visual,
                "scene_change": scene,
                "context_shift": shift,
                "media_activity": max(audio_energy, audio_peak, voice, speech, visual, scene, shift),
            }


def _unit(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(1.0, float(value)))
