"""Export packaging: ZIP bundles, metadata, file info."""

from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.config import settings
from app.core.logging import get_logger
from app.core.security import sanitize_filename

logger = get_logger("services.export_manager")


@dataclass
class ExportFile:
    path: Path
    filename: str
    size: int
    duration: float
    width: int | None
    height: int | None


def export_filename(title: str, clip_id: str) -> str:
    stem = sanitize_filename(title, fallback="clip")
    if stem.lower().endswith(".mp4"):
        stem = stem[:-4]
    stem = stem[:70] or "clip"
    return f"{stem}_{clip_id[-6:]}.mp4"


def collect_export_files(clips: Iterable[Any]) -> list[ExportFile]:
    files: list[ExportFile] = []
    for clip in clips:
        if not clip.output_path:
            continue
        path = Path(clip.output_path)
        if not path.exists() or path.stat().st_size == 0:
            continue
        files.append(
            ExportFile(
                path=path,
                filename=export_filename(clip.title, clip.id),
                size=path.stat().st_size,
                duration=clip.duration,
                width=clip.out_width,
                height=clip.out_height,
            )
        )
    return files


def build_bundle(clips: list[Any], project_title: str, output_path: Path) -> tuple[Path, int]:
    """Create a ZIP with rendered MP4s and a metadata manifest."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    files = collect_export_files(clips)
    if not files:
        raise ValueError("No rendered clips available for export.")

    manifest = {
        "app": "ClipForge AI",
        "project": project_title,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "clips": [
            {
                "clip_id": clip.id,
                "title": clip.title,
                "start": clip.start,
                "end": clip.end,
                "duration": clip.duration,
                "score": clip.composite_score,
                "scores": clip.scores_json,
                "category": clip.category,
                "reason": clip.reason,
                "filename": item.filename,
                "width": item.width,
                "height": item.height,
                "rendered_at": clip.rendered_at.isoformat() if clip.rendered_at else None,
            }
            for clip, item in zip([c for c in clips if c.output_path and Path(c.output_path).exists()], files)
        ],
    }

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for item in files:
            archive.write(item.path, arcname=item.filename)
        archive.writestr("metadata.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    logger.info("Built export bundle %s with %d clip(s)", output_path.name, len(files))
    return output_path, len(files)


def remove_project_files(project_id: str, source_path: str | None, clip_paths: list[str]) -> None:
    """Best-effort cleanup of files owned by a project."""
    for raw in [source_path, *clip_paths]:
        if not raw:
            continue
        path = Path(raw)
        try:
            resolved = path.resolve()
            resolved.relative_to(settings.storage_path.resolve())
        except (ValueError, OSError):
            continue
        try:
            if resolved.is_file():
                resolved.unlink(missing_ok=True)
            elif resolved.is_dir():
                shutil.rmtree(resolved, ignore_errors=True)
        except OSError as exc:
            logger.warning("Could not remove %s: %s", resolved, exc)

# ---------------------------------------------------------------------------
# Lightweight source previews (browser-friendly, cached)
# ---------------------------------------------------------------------------

_PREVIEW_LOCKS: dict[str, "threading.Lock"] = {}
_PREVIEW_GUARD = __import__("threading").Lock()


def _preview_lock(clip_id: str):
    import threading

    with _PREVIEW_GUARD:
        lock = _PREVIEW_LOCKS.get(clip_id)
        if lock is None:
            lock = threading.Lock()
            _PREVIEW_LOCKS[clip_id] = lock
        return lock


def preview_signature(source_path: Path, start: float, end: float) -> str:
    """Fingerprint everything that changes the bytes of a cached preview.

    A stale preview used to survive clip edits because the cache only recorded
    the encoder settings. Including the source stat and the exact bounds keeps
    repeated range requests fast without serving the wrong moment.
    """

    try:
        stat_result = source_path.stat()
        source_stamp = f"{stat_result.st_size}:{stat_result.st_mtime_ns}"
    except OSError:
        source_stamp = "missing"
    raw = (
        f"v2|{settings.preview_max_width}|{settings.preview_crf}|"
        f"{start:.3f}|{end:.3f}|{source_stamp}|{source_path}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_preview(source_path: Path, output_path: Path, start: float, end: float, clip_id: str) -> Path:
    """Transcode a cached preview of a source range.

    Previews are cached next to rendered clips. The lock prevents duplicate
    transcodes when the browser opens several range requests at once. The
    preview is capped at PREVIEW_MAX_WIDTH (never upscaled) and encoded with a
    quality-oriented CRF so it represents the source faithfully.
    """
    from app.core.process import run_command

    duration = max(0.5, end - start)
    signature = preview_signature(source_path, start, end)
    meta_path = output_path.with_suffix(".meta")

    # Fast path: most range requests only read an existing preview. Avoid the
    # per-clip lock so one long first build cannot serialize later seeks.
    if output_path.exists() and output_path.stat().st_size > 4096:
        try:
            if meta_path.read_text(encoding="utf-8").strip() == signature:
                return output_path
        except OSError:
            pass

    lock = _preview_lock(clip_id)
    with lock:
        if output_path.exists() and output_path.stat().st_size > 4096:
            try:
                cached = meta_path.read_text(encoding="utf-8").strip()
            except OSError:
                cached = ""
            if cached == signature:
                return output_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        result = run_command(
            [
                settings.ffmpeg_binary,
                "-y",
                "-v",
                "error",
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(source_path),
                "-vf",
                f"scale=w='min({settings.preview_max_width},iw)':h=-2:flags=lanczos:"
                f"in_range=auto:out_range=limited",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                str(settings.preview_crf),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            timeout=600,
            check=False,
        )
        if result.returncode != 0 or not output_path.exists():
            raise ValueError(result.stderr_tail or "Preview transcode failed")
        meta_path.write_text(signature, encoding="utf-8")
        return output_path
