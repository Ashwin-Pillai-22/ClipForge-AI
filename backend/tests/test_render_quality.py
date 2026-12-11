"""Quality defaults for URL downloads and vertical rendering."""

from __future__ import annotations

from app.config import settings
from app.services.face_tracker import ReframePlan
from app.services.video_editor import _video_chain
from app.services.youtube import build_format_selector


def _chain(width: int, height: int, *, sharpen: float = 0.4) -> str:
    return _video_chain(
        source_width=width,
        source_height=height,
        duration=30.0,
        reframe=ReframePlan(layout="single", focus_keyframes=[(0.0, 0.5)]),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        sharpen=sharpen,
    )


def test_download_selector_does_not_cap_to_mp4():
    selector = build_format_selector(2160)
    assert "ext=mp4" not in selector
    assert selector.startswith("bv*[height<=2160][dynamic_range=SDR]+ba[ext=m4a]")
    assert "bv*+ba/b" in selector


def test_download_selector_height_cap_is_optional():
    selector = build_format_selector(0)
    assert "[height<=" not in selector
    assert selector.startswith("bv*[dynamic_range=SDR]+ba[ext=m4a]")


def test_upscaled_crop_is_sharpened_before_captions():
    chain = _chain(1280, 720)
    assert "unsharp=5:5:0.400:5:5:0" in chain
    # Captions must be drawn after sharpening so the text stays crisp.
    assert chain.index("unsharp=") < chain.index("ass=filename=")


def test_native_resolution_source_is_not_sharpened():
    # 2160p landscape yields a ~1216 px wide crop, which is downscaled to 1080.
    chain = _chain(3840, 2160)
    assert "unsharp=" not in chain


def test_sharpening_can_be_disabled():
    chain = _chain(1280, 720, sharpen=0.0)
    assert "unsharp=" not in chain


def test_output_range_is_normalized_to_limited():
    # Full-range (yuvj420p) phone/screen sources must be converted so social
    # platforms do not wash out or crush the colors.
    chain = _chain(1280, 720)
    assert "in_range=auto:out_range=limited" in chain
    assert chain.endswith("[v]")


def test_aspect_ratios_use_their_own_canvas():
    landscape = _video_chain(
        source_width=1280,
        source_height=720,
        duration=30.0,
        reframe=ReframePlan(layout="single", focus_keyframes=[(0.0, 0.5)]),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        out_width=1920,
        out_height=1080,
    )
    square = _video_chain(
        source_width=1280,
        source_height=720,
        duration=30.0,
        reframe=ReframePlan(layout="single", focus_keyframes=[(0.0, 0.5)]),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        out_width=1080,
        out_height=1080,
    )
    assert "scale=1920:1080" in landscape
    assert "scale=1080:1080" in square


def test_captions_filter_can_be_disabled():
    chain = _video_chain(
        source_width=1280,
        source_height=720,
        duration=30.0,
        reframe=ReframePlan(layout="single", focus_keyframes=[(0.0, 0.5)]),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        captions=False,
    )
    assert "ass=filename=" not in chain
    assert chain.endswith("format=yuv420p[v]")


def test_quality_defaults_are_high():
    assert settings.render_crf == 18
    assert settings.render_preset == "medium"
    assert settings.render_audio_bitrate == "256k"
    assert settings.preview_max_width == 1080
    assert settings.preview_crf == 22
    assert settings.download_max_height == 2160


def test_disk_check_reports_true_requirement(monkeypatch, tmp_path):
    from collections import namedtuple

    import pytest

    from app.services import video_analyzer
    from app.core.exceptions import DiskSpaceError

    Usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(video_analyzer.settings, "disk_safety_margin_mb", 512)

    # 1.7 GB free is enough for a 0.6 GB render plus 512 MB headroom.
    monkeypatch.setattr(video_analyzer.shutil, "disk_usage", lambda _path: Usage(10**11, 10**11 - 1700 * 1024**2, 1700 * 1024**2))
    video_analyzer.check_disk_space(600 * 1024**2, tmp_path)

    # Below the requirement the error must name the real total, not just the base.
    monkeypatch.setattr(video_analyzer.shutil, "disk_usage", lambda _path: Usage(10**11, 10**11 - 900 * 1024**2, 900 * 1024**2))
    with pytest.raises(DiskSpaceError) as excinfo:
        video_analyzer.check_disk_space(600 * 1024**2, tmp_path)
    message = str(excinfo.value)
    assert "1.1 GB" in message
    assert "512 MB headroom" in message
