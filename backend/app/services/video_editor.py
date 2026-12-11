"""FFmpeg rendering: vertical crop, face-aware reframing, burned captions.

Every render is verified with ffprobe before the caller may mark the clip as
complete. The exact command and reframe plan are returned for reproducibility.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.exceptions import AppError, RenderError
from app.core.logging import get_logger
from app.core.process import run_command
from app.services.face_tracker import ReframePlan, analyze_reframe, piecewise_linear_expr
from app.services.scene_detector import SceneInfo, detect_scene_cuts
from app.services.subtitle_generator import SubtitleStyle, write_ass

logger = get_logger("services.video_editor")

OUT_WIDTH = 1080
OUT_HEIGHT = 1920
TARGET_ASPECT = OUT_WIDTH / OUT_HEIGHT  # 0.5625

# Output canvases. All are 1080-class and even-sized so H.264 4:2:0 encoding is
# valid without a final pad/crop step. 720p keeps the exact same aspect ratio at
# two thirds of the linear size, which is useful for faster draft renders.
ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
}

RESOLUTION_SCALE: dict[str, float] = {
    "1080p": 1.0,
    "720p": 2 / 3,
}


def resolve_output_size(aspect_ratio: str | None, resolution: str | None = "1080p") -> tuple[int, int]:
    width, height = ASPECT_DIMENSIONS.get(
        str(aspect_ratio or "9:16"), ASPECT_DIMENSIONS["9:16"]
    )
    scale = RESOLUTION_SCALE.get(str(resolution or "1080p"), 1.0)
    if scale == 1.0:
        return width, height
    return _even(width * scale), _even(height * scale)


@dataclass
class RenderResult:
    output_path: Path
    thumbnail_path: Path | None
    width: int
    height: int
    duration: float
    file_size: int
    render_ms: int
    command: list[str]
    reframe: dict[str, Any] = field(default_factory=dict)
    scene: dict[str, Any] = field(default_factory=dict)
    facecam: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)


def _even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def _crop_rect(rect: Any, width: int, height: int) -> tuple[int, int, int, int] | None:
    """Validate and even-round a pixel rect against its frame."""
    if not isinstance(rect, dict):
        return None
    try:
        w = _even(int(rect["w"]))
        h = _even(int(rect["h"]))
        x = _even(int(rect["x"]))
        y = _even(int(rect["y"]))
    except (KeyError, TypeError, ValueError):
        return None
    width = max(2, _even(width))
    height = max(2, _even(height))
    w = max(2, min(width, w))
    h = max(2, min(height, h))
    x = max(0, min(width - w, x))
    y = max(0, min(height - h, y))
    return x, y, w, h


def _active_facecam_plan(plan: Any) -> dict[str, Any] | None:
    if not isinstance(plan, dict) or plan.get("available") is False:
        return None
    if str(plan.get("layout") or "") not in ("gameplay_only", "gameplay_facecam", "facecam_only"):
        return None
    return plan if isinstance(plan.get("base_crop"), dict) else None


def _escape_filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:")


_SILENCE_RE = re.compile(r"silence_(start|end):\s*([0-9]+(?:\.[0-9]+)?)")


def _detect_dead_air(
    source_path: Path, start: float, duration: float, threshold_sec: float
) -> list[tuple[float, float]]:
    """Find long silent gaps inside a clip using FFmpeg's silencedetect.

    Only gaps longer than ``threshold_sec`` are returned, with a small safety
    margin so the tail of a word is never cut. The caller uses the result to
    drop frames and audio samples in lockstep; burned captions are applied
    before the cut so their timing follows the tightened video.
    """

    command = [
        settings.ffmpeg_binary,
        "-hide_banner",
        "-nostats",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_path),
        "-af",
        f"silencedetect=noise=-35dB:d={max(0.3, threshold_sec):.2f}",
        "-f",
        "null",
        "-",
    ]
    try:
        result = run_command(command, timeout=180, check=False)
        text = f"{result.stderr or ''}\n{result.stdout or ''}"
        starts = [float(value) for name, value in _SILENCE_RE.findall(text) if name == "start"]
        ends = [float(value) for name, value in _SILENCE_RE.findall(text) if name == "end"]
    except Exception:  # pragma: no cover - detection is an optional enhancement
        return []

    ranges: list[tuple[float, float]] = []
    for begin in starts:
        finish = next((value for value in ends if value >= begin), None)
        if finish is None:
            finish = duration
        # Keep a 120 ms guard around speech and never trim the first/last beat.
        left = max(0.0, begin + 0.12)
        right = min(duration, finish - 0.12)
        if right - left >= max(0.3, threshold_sec) and left > 0.25 and right < duration - 0.25:
            ranges.append((left, right))
    # A pathological silence-heavy clip should not be shredded.
    if sum(end - begin for begin, end in ranges) > duration * 0.45:
        return []
    return ranges


def _dead_air_expression(ranges: list[tuple[float, float]]) -> str | None:
    if not ranges:
        return None
    return "+".join(f"between(t,{begin:.3f},{end:.3f})" for begin, end in ranges)


def _video_chain(
    *,
    source_width: int,
    source_height: int,
    duration: float,
    reframe: ReframePlan,
    zoom: bool,
    zoom_amount: float,
    fps: int,
    ass_filename: str,
    split_layout: bool,
    sharpen: float = 0.0,
    out_width: int = OUT_WIDTH,
    out_height: int = OUT_HEIGHT,
    captions: bool = True,
    facecam_plan: dict[str, Any] | None = None,
    dead_air_expression: str | None = None,
) -> str:
    """Build the video filter chain ending in [v]."""
    out_width = _even(out_width)
    out_height = _even(out_height)
    target_aspect = out_width / max(1, out_height)
    aspect = source_width / max(1, source_height)
    chains: list[str] = []
    # How much the cropped window has to grow to reach the output width. When it
    # is a significant upscale we add mild sharpening to offset the softness.
    upscale = 1.0

    facecam_plan = facecam_plan or {}
    facecam_layout = str(facecam_plan.get("layout") or "")
    facecam_base = _crop_rect(facecam_plan.get("base_crop"), source_width, source_height)
    if facecam_layout in ("gameplay_only", "gameplay_facecam", "facecam_only") and facecam_base:
        bx, by, bw, bh = facecam_base
        upscale = out_width / max(1, bw)
        base_filter = (
            f"crop={bw}:{bh}:{bx}:{by},"
            f"scale={out_width}:{out_height}:flags=lanczos:"
            f"in_range=auto:out_range=limited,setsar=1"
        )
        cam = _crop_rect(facecam_plan.get("facecam_crop"), source_width, source_height)
        overlay = _crop_rect(facecam_plan.get("overlay"), out_width, out_height)
        if facecam_layout == "gameplay_facecam" and cam and overlay:
            cx, cy, cw, ch = cam
            ox, oy, ow, oh = overlay
            chains.append(
                f"[0:v]split=2[fs][fc];"
                f"[fs]{base_filter}[base];"
                f"[fc]crop={cw}:{ch}:{cx}:{cy},"
                f"scale={ow}:{oh}:flags=lanczos:"
                f"in_range=auto:out_range=limited,setsar=1[cam];"
                f"[base][cam]overlay={ox}:{oy}:shortest=1[base]"
            )
        else:
            chains.append(f"[0:v]{base_filter}[base]")
    elif split_layout and len(reframe.speaker_x) >= 2 and aspect > 1.05:
        # Two stacked panels, one per speaker.
        panel_w = min(source_width, _even(source_height * (out_width / (out_height / 2))))
        panel_h = source_height
        upscale = out_width / max(1, panel_w)
        left_x = max(0, min(source_width - panel_w, _even(reframe.speaker_x[0] * source_width - panel_w / 2)))
        right_x = max(0, min(source_width - panel_w, _even(reframe.speaker_x[1] * source_width - panel_w / 2)))
        chains.append(
            f"[0:v]split=2[va][vb];"
            f"[va]crop={panel_w}:{panel_h}:{left_x}:0,"
            f"scale={out_width}:{out_height // 2}:force_original_aspect_ratio=increase:"
            f"in_range=auto:out_range=limited,"
            f"crop={out_width}:{out_height // 2},setsar=1[pa];"
            f"[vb]crop={panel_w}:{panel_h}:{right_x}:0,"
            f"scale={out_width}:{out_height // 2}:force_original_aspect_ratio=increase:"
            f"in_range=auto:out_range=limited,"
            f"crop={out_width}:{out_height // 2},setsar=1[pb];"
            f"[pa][pb]vstack=inputs=2[base]"
        )
    elif aspect >= target_aspect:
        # Landscape/square source: crop a tracked window at source resolution,
        # then scale it up to the output size (cheaper and sharper than
        # upscaling the whole frame first).
        crop_w = min(source_width, _even(source_height * target_aspect))
        upscale = out_width / max(1, crop_w)
        max_x = max(0, source_width - crop_w)
        keyframes = [(t, x * source_width - crop_w / 2) for t, x in reframe.focus_keyframes]
        if not keyframes:
            keyframes = [(0.0, (source_width - crop_w) / 2)]
        x_expr = piecewise_linear_expr(keyframes, clamp_low=0, clamp_high=max_x)
        chains.append(
            f"[0:v]crop={crop_w}:{source_height}:x='{x_expr}':y=0,"
            f"scale={out_width}:{out_height}:flags=lanczos:"
            f"in_range=auto:out_range=limited,setsar=1[base]"
        )
    else:
        # Taller than the target: fit width and crop vertically around centre.
        scaled_h = _even(out_width / max(0.01, aspect))
        upscale = out_width / max(1, source_width)
        y_expr = str(max(0, (scaled_h - out_height) // 2))
        chains.append(
            f"[0:v]scale={out_width}:{scaled_h}:flags=lanczos:"
            f"in_range=auto:out_range=limited,"
            f"crop={out_width}:{out_height}:x=0:y={y_expr},setsar=1[base]"
        )

    tail: list[str] = []
    if zoom and zoom_amount > 0:
        zoom_duration = max(0.5, duration)
        tail.append(
            f"scale=w='{out_width}*(1+{zoom_amount:.4f}*min(t/{zoom_duration:.3f},1))':"
            f"h='{out_height}*(1+{zoom_amount:.4f}*min(t/{zoom_duration:.3f},1))':eval=frame:flags=bicubic,"
            f"crop={out_width}:{out_height}:(iw-{out_width})/2:(ih-{out_height})/2"
        )
    tail.append(f"fps={fps}")
    if sharpen > 0 and upscale >= 1.25:
        tail.append(f"unsharp=5:5:{sharpen:.3f}:5:5:0")
    if captions:
        tail.append(f"ass=filename={ass_filename}")
    tail.append("format=yuv420p")

    video = ";".join(chains) + ";" + "[base]" + ",".join(tail)
    if dead_air_expression:
        # Captions are already burned at this point, so retiming preserves
        # their sync with the remaining speech.
        video += f",select='not({dead_air_expression})',setpts=N/FRAME_RATE/TB"
    return video + "[v]"


def _audio_chain(
    *,
    has_audio: bool,
    duration: float,
    normalize: bool,
    music_path: Path | None,
    music_volume: float,
    dead_air_expression: str | None = None,
) -> str:
    if not has_audio:
        return f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[a]"

    parts: list[str] = []
    if normalize:
        parts.append("[0:a]loudnorm=I=-16:TP=-1.5:LRA=11[sp]")

    if music_path and music_path.exists():
        parts.append(
            f"[1:a]volume={music_volume:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[mus]"
        )
        if normalize:
            parts.append("[sp]asplit=2[spmix][spsc]")
            parts.append("[mus][spsc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[ducked]")
            parts.append(
                "[spmix][ducked]amix=inputs=2:duration=first:dropout_transition=2,"
                "alimiter=limit=0.95[a]"
            )
        else:
            parts.append(
                "[0:a][mus]amix=inputs=2:duration=first:dropout_transition=2,"
                "alimiter=limit=0.95[a]"
            )
    else:
        parts.append("[sp]aresample=48000[a]" if normalize else "[0:a]aresample=48000[a]")

    chain = ";".join(parts)
    if dead_air_expression:
        chain = chain.replace("[a]", "[rawa]") + (
            f";[rawa]aselect='not({dead_air_expression})',asetpts=N/SR/TB[a]"
        )
    return chain


def render_clip(
    *,
    source_path: Path,
    output_path: Path,
    thumbnail_path: Path | None,
    start: float,
    end: float,
    segments: list[dict[str, Any]],
    source_width: int,
    source_height: int,
    has_audio: bool,
    render_settings: dict[str, Any] | None = None,
    music_path: Path | None = None,
    fps: int | None = None,
    mood: Any = None,
    log=None,
    facecam_plan: dict[str, Any] | None = None,
) -> RenderResult:
    started = time.perf_counter()
    settings_dict = dict(render_settings or {})
    duration = round(max(0.5, end - start), 3)
    fps = fps or settings.render_fps
    warnings: list[str] = []
    aspect_ratio = str(settings_dict.get("aspect_ratio") or "9:16")
    out_width, out_height = resolve_output_size(
        aspect_ratio, settings_dict.get("output_resolution")
    )
    captions_enabled = bool(settings_dict.get("captions_enabled", True))
    # ``video_crf`` is optional: leaving it unset keeps the deployment-wide
    # RENDER_CRF so existing renders are unchanged.
    crf = settings_dict.get("video_crf")
    crf = settings.render_crf if crf is None else int(crf)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if thumbnail_path:
        thumbnail_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = output_path.parent

    if not source_path.exists():
        raise RenderError("Source video is missing.", code="SOURCE_MISSING")

    # 1. Reframe analysis. A facecam layout is already deterministic, so the
    # face-tracking pass is skipped entirely (the detector ran at analysis time).
    active_facecam = _active_facecam_plan(facecam_plan)
    if active_facecam:
        reframe = ReframePlan(
            layout="facecam",
            notes=[],
            method="facecam",
            detection_rate=1.0,
        )
        warnings.append(f"Facecam layout applied: {active_facecam.get('layout')}.")
    else:
        reframe = analyze_reframe(
            source_path,
            start=start,
            end=end,
            sample_fps=settings.reframe_sample_fps,
            mode=str(settings_dict.get("reframe_mode", "auto")),
            manual_focus_x=settings_dict.get("manual_focus_x"),
        )
    warnings.extend(reframe.notes)
    if log:
        if active_facecam:
            log.info("Facecam layout: %s", active_facecam.get("layout"))
        log.info(
            "Reframe plan: %s (method=%s, faces=%.0f%%)",
            reframe.layout,
            reframe.method,
            reframe.detection_rate * 100,
        )

    # 2. Scene metadata
    scene = detect_scene_cuts(source_path, start, end)

    # 3. Captions
    style = SubtitleStyle.from_settings(
        settings_dict,
        mood=mood,
        play_res_x=out_width,
        play_res_y=out_height,
    )
    ass_path = work_dir / "captions.ass"
    write_ass(
        segments,
        start=start,
        end=end,
        style=style,
        output_path=ass_path,
        play_res_x=out_width,
        play_res_y=out_height,
    )
    if log and style.mood:
        log.info(
            "Caption package: mood=%s animation=%s mode=%s aspect=%s",
            style.mood,
            style.animation,
            "sentence" if style.sentence_mode else "word",
            aspect_ratio,
        )

    # 4. Filtergraph
    dead_ranges: list[tuple[float, float]] = []
    if has_audio and bool(settings_dict.get("remove_dead_air", False)):
        dead_ranges = _detect_dead_air(
            source_path,
            start,
            duration,
            float(settings_dict.get("dead_air_threshold_sec", 0.85) or 0.85),
        )
        if dead_ranges:
            warnings.append(f"Removed {len(dead_ranges)} silent gap(s) while keeping speech intact.")
    dead_air_expression = _dead_air_expression(dead_ranges)

    # Split-screen only makes sense on a vertical canvas.
    split_layout = reframe.layout == "split" and aspect_ratio == "9:16" and not active_facecam
    video_chain = _video_chain(
        source_width=source_width,
        source_height=source_height,
        duration=duration,
        reframe=reframe,
        zoom=bool(settings_dict.get("zoom", False)),
        zoom_amount=float(settings_dict.get("zoom_amount", 0.04) or 0.04),
        fps=fps,
        ass_filename="captions.ass",
        split_layout=split_layout,
        sharpen=float(settings.render_sharpen),
        out_width=out_width,
        out_height=out_height,
        captions=captions_enabled,
        facecam_plan=active_facecam,
        dead_air_expression=dead_air_expression,
    )
    audio_chain = _audio_chain(
        has_audio=has_audio,
        duration=duration,
        normalize=bool(settings_dict.get("normalize_audio", True)),
        music_path=music_path,
        music_volume=float(settings_dict.get("music_volume", settings.music_volume) or settings.music_volume),
        dead_air_expression=dead_air_expression,
    )

    command: list[str] = [
        settings.ffmpeg_binary,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_path),
    ]
    if music_path and music_path.exists():
        command += ["-stream_loop", "-1", "-i", str(music_path)]

    command += [
        "-filter_complex",
        video_chain + ";" + audio_chain,
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-preset",
        settings.render_preset,
        "-crf",
        str(crf),
        "-profile:v",
        "high",
        "-level",
        "4.1",
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
        "-r",
        str(fps),
        "-c:a",
        "aac",
        "-b:a",
        settings.render_audio_bitrate,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        "-t",
        f"{duration:.3f}",
        str(output_path),
    ]

    if log:
        log.info("Rendering %s (%.1fs, %s)", output_path.name, duration, reframe.layout)
        log.debug("FFmpeg command: %s", " ".join(shlex.quote(part) for part in command))

    try:
        run_command(
            command,
            timeout=settings.ffmpeg_timeout_sec,
            cwd=work_dir,
            check=True,
            error_factory=RenderError,
        )
    except AppError as exc:
        if split_layout:
            # Split-screen is the riskiest layout: retry once as a single tracked crop.
            if log:
                log.warning("Split layout failed, retrying with single-speaker reframe: %s", exc.message)
            reframe = analyze_reframe(
                source_path,
                start=start,
                end=end,
                sample_fps=settings.reframe_sample_fps,
                mode="single",
            )
            video_chain = _video_chain(
                source_width=source_width,
                source_height=source_height,
                duration=duration,
                reframe=reframe,
                zoom=bool(settings_dict.get("zoom", False)),
                zoom_amount=float(settings_dict.get("zoom_amount", 0.04) or 0.04),
                fps=fps,
                ass_filename="captions.ass",
                split_layout=False,
                sharpen=float(settings.render_sharpen),
                out_width=out_width,
                out_height=out_height,
                captions=captions_enabled,
                facecam_plan=active_facecam,
                dead_air_expression=dead_air_expression,
            )
            retry_command = list(command)
            filter_index = retry_command.index("-filter_complex")
            retry_command[filter_index + 1] = video_chain + ";" + audio_chain
            run_command(
                retry_command,
                timeout=settings.ffmpeg_timeout_sec,
                cwd=work_dir,
                check=True,
                error_factory=RenderError,
            )
            command = retry_command
        else:
            raise

    if not output_path.exists() or output_path.stat().st_size < 10_000:
        raise RenderError(
            "FFmpeg reported success but the output file is missing or too small.",
            hint="Check free disk space and the render log.",
        )

    # 5. Verify output. Dead-air trimming intentionally produces a shorter
    # file, so verification uses the expected remaining duration instead of
    # the original clip length.
    expected_duration = duration - sum(end - begin for begin, end in dead_ranges) if dead_ranges else duration
    probe = _verify_output(output_path, expected_duration, out_width, out_height)
    warnings.extend(probe.get("warnings", []))

    # 6. Thumbnail from the rendered clip
    rendered_thumb: Path | None = None
    if thumbnail_path:
        rendered_thumb = _make_thumbnail(output_path, thumbnail_path, duration, out_width, out_height)

    render_ms = int((time.perf_counter() - started) * 1000)
    if log:
        log.info(
            "Rendered %s in %.1fs (%.1f MB, %dx%d)",
            output_path.name,
            render_ms / 1000,
            output_path.stat().st_size / 1024**2,
            probe.get("width", out_width),
            probe.get("height", out_height),
        )

    return RenderResult(
        output_path=output_path,
        thumbnail_path=rendered_thumb,
        width=int(probe.get("width") or out_width),
        height=int(probe.get("height") or out_height),
        duration=float(probe.get("duration") or duration),
        file_size=output_path.stat().st_size,
        render_ms=render_ms,
        command=command,
        reframe=reframe.to_dict(),
        scene={"cuts": scene.cuts, "scene_count": scene.scene_count, "method": scene.method},
        facecam=active_facecam,
        warnings=warnings,
    )


def _verify_output(
    path: Path,
    requested_duration: float,
    expected_width: int = OUT_WIDTH,
    expected_height: int = OUT_HEIGHT,
) -> dict[str, Any]:
    result = run_command(
        [
            settings.ffprobe_binary,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise RenderError(
            "Rendered file could not be verified with ffprobe.",
            detail=result.stderr_tail,
            hint="The render may be corrupt. Try regenerating the clip.",
        )
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RenderError("ffprobe returned malformed JSON for the render.", detail=str(exc)) from exc

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    warnings: list[str] = []
    if video is None:
        raise RenderError("Rendered file has no video stream.")
    if audio is None:
        raise RenderError("Rendered file has no audio stream.")
    if video.get("codec_name") != "h264":
        raise RenderError(f"Expected H.264 video, got {video.get('codec_name')}.")
    if audio.get("codec_name") != "aac":
        raise RenderError(f"Expected AAC audio, got {audio.get('codec_name')}.")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if (width, height) != (expected_width, expected_height):
        raise RenderError(f"Expected {expected_width}x{expected_height}, got {width}x{height}.")

    duration = float((data.get("format") or {}).get("duration") or 0.0)
    tolerance = max(0.75, requested_duration * 0.04)
    if abs(duration - requested_duration) > tolerance:
        raise RenderError(
            f"Rendered duration {duration:.2f}s differs from requested {requested_duration:.2f}s.",
            hint="The source may be shorter than the clip range. Adjust the clip end time.",
        )
    return {"width": width, "height": height, "duration": duration, "warnings": warnings}


def _make_thumbnail(
    video_path: Path,
    output_path: Path,
    duration: float,
    out_width: int = OUT_WIDTH,
    out_height: int = OUT_HEIGHT,
) -> Path | None:
    timestamp = max(0.2, min(duration * 0.2, 4.0))
    result = run_command(
        [
            settings.ffmpeg_binary,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={max(2, out_width // 2)}:{max(2, out_height // 2)}",
            "-q:v",
            "3",
            str(output_path),
        ],
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not output_path.exists():
        logger.warning("Thumbnail generation failed: %s", result.stderr_tail)
        return None
    return output_path
