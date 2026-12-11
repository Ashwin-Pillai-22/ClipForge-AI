"""Cached audio/visual intensity profile for recorded video.

The profile is computed once per source fingerprint and reused by detection and
ranking. It gives the LLM/ranker objective evidence for reactions that are
invisible in a transcript: screaming, laughter, applause, sudden action, music
drops, and quiet-but-tense stretches.
"""

from __future__ import annotations

import hashlib
import json
import math
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.config import settings
from app.core.logging import get_logger

logger = get_logger("services.media_signals")

_CACHE_VERSION = 1
_COLUMNS = (
    "audio_energy",
    "audio_peak",
    "voice_activity",
    "speech_activity",
    "visual_activity",
    "scene_change",
    "context_shift",
)


@dataclass
class MediaSignalProfile:
    source_path: Path
    audio_path: Path | None = None
    sample_fps: float = 1.0
    cache_dir: Path | None = None

    def __post_init__(self) -> None:
        self._rows: list[dict[str, float]] = []
        self._loaded = False
        self._fingerprint = ""

    # -- public API -----------------------------------------------------

    def ensure(self) -> bool:
        """Load or compute the profile. Returns True when signals are usable."""

        if self._loaded:
            return bool(self._rows)
        self._loaded = True
        self._fingerprint = self._fingerprint_source()
        cached = self._read_cache()
        if cached is not None:
            self._rows = cached
            return bool(self._rows)

        rows = self._compute()
        if not rows:
            return False
        self._rows = self._normalize(rows)
        self._write_cache()
        return True

    def signals_for(self, start: float, end: float) -> dict[str, float]:
        """Aggregate normalized signals over a candidate time range."""

        if not self.ensure() or not self._rows:
            return {}
        start = max(0.0, float(start))
        end = max(start + 0.1, float(end))
        rows = [
            row for row in self._rows
            if row["t"] >= start - 1.0 and row["t"] <= end + 1.0
        ]
        if not rows:
            rows = sorted(
                self._rows,
                key=lambda row: min(abs(row["t"] - start), abs(row["t"] - end)),
            )[:3]
        if not rows:
            return {}

        result: dict[str, float] = {}
        for column in _COLUMNS:
            values = [float(row.get(column, 0.0)) for row in rows]
            # Peaks matter most for reactions; use a blend so sustained builds
            # still contribute without being drowned out by one loud frame.
            result[column] = round(
                0.65 * max(values) + 0.35 * (sum(values) / len(values)), 3
            )
        result["media_activity"] = round(max(result.values(), default=0.0), 3)
        return result

    def stats(self) -> dict[str, Any]:
        return {
            "samples": len(self._rows),
            "fingerprint": self._fingerprint,
            "cache_dir": str(self.cache_dir or self._default_cache_dir()),
        }

    # -- fingerprint + cache --------------------------------------------

    def _fingerprint_source(self) -> str:
        digest = hashlib.sha256()
        for path in (self.source_path, self.audio_path):
            if path is None:
                continue
            digest.update(str(Path(path).resolve()).encode("utf-8", "replace"))
            try:
                stat = Path(path).stat()
                digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode("ascii"))
            except OSError:
                digest.update(b"missing")
        return digest.hexdigest()[:24]

    def _default_cache_dir(self) -> Path:
        return settings.storage_path / "media-signals"

    def _cache_path(self) -> Path:
        directory = self.cache_dir or self._default_cache_dir()
        return directory / f"{self._fingerprint}.json"

    def _read_cache(self) -> list[dict[str, float]] | None:
        try:
            payload = json.loads(self._cache_path().read_text(encoding="utf-8"))
            if payload.get("version") != _CACHE_VERSION:
                return None
            rows = payload.get("rows") or []
            if not isinstance(rows, list):
                return None
            return [{"t": float(row["t"]), **{c: float(row.get(c, 0.0)) for c in _COLUMNS}} for row in rows]
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _write_cache(self) -> None:
        try:
            path = self._cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"version": _CACHE_VERSION, "rows": self._rows}),
                encoding="utf-8",
            )
        except OSError:
            logger.debug("Could not write media signal cache", exc_info=True)

    # -- extraction -----------------------------------------------------

    def _compute(self) -> list[dict[str, float]]:
        audio_rows = self._audio_rows()
        visual_rows = self._visual_rows()
        if not audio_rows and not visual_rows:
            return []

        visual_by_second = {round(row["t"]): row for row in visual_rows}
        seconds = sorted(set([round(row["t"]) for row in audio_rows]) | set(visual_by_second))
        merged: list[dict[str, float]] = []
        for second in seconds:
            audio = next((row for row in audio_rows if round(row["t"]) == second), None)
            visual = visual_by_second.get(second)
            merged.append(
                {
                    "t": float(second),
                    "audio_energy": float(audio["rms"]) if audio else 0.0,
                    "audio_peak": float(audio["peak"]) if audio else 0.0,
                    "voice_activity": float(audio["voice"]) if audio else 0.0,
                    "speech_activity": float(audio["speech"]) if audio else 0.0,
                    "visual_activity": float(visual["visual"]) if visual else 0.0,
                    "scene_change": float(visual["scene"]) if visual else 0.0,
                    "context_shift": 0.0,
                }
            )
        return merged

    def _audio_rows(self) -> list[dict[str, float]]:
        path = self.audio_path
        if path is None or not Path(path).exists():
            return []
        try:
            with wave.open(str(path), "rb") as wav:
                rate = wav.getframerate()
                width = wav.getsampwidth()
                channels = wav.getnchannels()
                raw = wav.readframes(wav.getnframes())
        except (OSError, wave.Error):
            return []
        if rate <= 0 or not raw:
            return []

        dtype = {1: np.uint8, 2: "<i2", 4: "<i4"}.get(width)
        if dtype is None:
            return []
        samples = np.frombuffer(raw, dtype=dtype).astype(np.float32)
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        max_value = 128.0 if width == 1 else float(2 ** (8 * width - 1))
        samples = (samples - (128.0 if width == 1 else 0.0)) / max_value

        window = max(1, int(rate))
        rows: list[dict[str, float]] = []
        for index, offset in enumerate(range(0, len(samples), window)):
            chunk = samples[offset : offset + window]
            if chunk.size < 256:
                break
            rms = float(np.sqrt(np.mean(chunk * chunk) + 1e-12))

            frame, hop = 1024, 512
            if chunk.size < frame:
                frames = np.zeros((1, frame), dtype=np.float32)
                frames[0, : chunk.size] = chunk[:frame]
            else:
                count = 1 + (chunk.size - frame) // hop
                frames = np.lib.stride_tricks.sliding_window_view(chunk, frame)[::hop][:count]
            spectrum = np.abs(
                np.fft.rfft(frames * np.hanning(frame).astype(np.float32), n=2048, axis=1)
            )
            freqs = np.fft.rfftfreq(2048, 1.0 / rate)
            band = (freqs >= 250.0) & (freqs <= 3400.0)
            band_ratio = spectrum[:, band].sum(axis=1) / (spectrum.sum(axis=1) + 1e-9)
            frame_rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
            active = (frame_rms > 0.006) & (band_ratio > 0.22) & (band_ratio < 0.99)
            voice = float(np.mean(active))
            rows.append(
                {
                    "t": float(offset / rate),
                    "rms": rms,
                    "peak": float(np.max(np.abs(chunk))),
                    "voice": voice,
                    "speech": voice * min(1.0, rms / 0.05),
                }
            )
            if len(rows) >= 7200:  # 2 hours at 1 Hz; protects memory on long files
                break
        return rows

    def _visual_rows(self) -> list[dict[str, float]]:
        try:
            import cv2
        except ImportError:  # pragma: no cover - opencv is a declared dependency
            return []
        capture = cv2.VideoCapture(str(self.source_path))
        if not capture.isOpened():
            capture.release()
            return []
        rows: list[dict[str, float]] = []
        previous: np.ndarray | None = None
        try:
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0) or 30.0
            interval = 1.0 / max(0.2, float(self.sample_fps))
            every = max(1, int(round(fps * interval)))
            for index in range(7200):
                ok, frame = capture.read()
                if not ok or frame is None:
                    break
                if index % every:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray = cv2.resize(gray, (128, 72), interpolation=cv2.INTER_AREA)
                if previous is not None:
                    diff = float(np.mean(cv2.absdiff(gray, previous))) / 255.0
                    rows.append(
                        {
                            "t": float(index / fps),
                            "visual": min(1.0, diff / 0.08),
                            "scene": min(1.0, diff / 0.28),
                        }
                    )
                previous = gray
        finally:
            capture.release()
        return rows

    # -- normalization --------------------------------------------------

    def _normalize(self, rows: list[dict[str, float]]) -> list[dict[str, float]]:
        sources = ("audio_energy", "audio_peak", "voice_activity", "speech_activity", "visual_activity", "scene_change")
        lows: dict[str, float] = {}
        highs: dict[str, float] = {}
        for column in sources:
            values = np.array([float(row.get(column, 0.0)) for row in rows], dtype=np.float32)
            low = float(np.percentile(values, 15))
            high = float(np.percentile(values, 92))
            lows[column] = low
            highs[column] = max(high, low + 1e-6)

        normalized: list[dict[str, float]] = []
        context: np.ndarray | None = None
        for row in rows:
            values: dict[str, float] = {"t": float(row["t"])}
            for column in sources:
                raw = float(row.get(column, 0.0))
                values[column] = round(_unit((raw - lows[column]) / (highs[column] - lows[column])), 3)
            vector = np.array(
                [values["audio_energy"], values["voice_activity"], values["visual_activity"], values["scene_change"]],
                dtype=np.float32,
            )
            if context is None:
                shift = 0.0
                context = vector * 0.5
            else:
                shift = _unit(float(np.linalg.norm(vector - context)) / 1.2)
                context = 0.8 * context + 0.2 * vector
            values["context_shift"] = round(shift, 3)
            normalized.append(values)
        return normalized


def _unit(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(1.0, float(value)))
