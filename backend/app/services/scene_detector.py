"""Scene cut detection (PySceneDetect) used as editorial metadata.

Runs only inside requested clip windows so long videos stay fast. Results are
stored with the clip and surfaced in the editor; they do not silently alter the
published score.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.logging import get_logger

logger = get_logger("services.scene_detector")


@dataclass
class SceneInfo:
    cuts: list[float]
    scene_count: int
    method: str = "pySceneDetect.ContentDetector"


def detect_scene_cuts(video_path: Path, start: float, end: float) -> SceneInfo:
    try:
        from scenedetect import ContentDetector, detect  # type: ignore
    except Exception as exc:  # pragma: no cover
        logger.warning("PySceneDetect unavailable: %s", exc)
        return SceneInfo(cuts=[], scene_count=0, method="unavailable")

    if end - start < 2:
        return SceneInfo(cuts=[], scene_count=0)

    try:
        scenes = detect(
            str(video_path),
            ContentDetector(threshold=30.0, min_scene_len=12),
            start_time=start,
            end_time=end,
            show_progress=False,
        )
    except Exception as exc:  # pragma: no cover - codec dependent
        logger.warning("Scene detection failed for %s: %s", video_path.name, exc)
        return SceneInfo(cuts=[], scene_count=0, method="failed")

    cuts = [round(scene[0].get_seconds() - start, 3) for scene in scenes[1:]]
    return SceneInfo(cuts=cuts, scene_count=len(scenes))
