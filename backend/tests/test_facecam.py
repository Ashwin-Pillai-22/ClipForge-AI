"""Facecam detection, geometry, render chain and API tests."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.models import Project
from app.db.session import init_db, session_scope
from app.main import app
from app.schemas.facecam import FacecamSelectionUpdate
from app.schemas.project import RenderSettings
from app.services import facecam_detector
from app.services.face_tracker import ReframePlan
from app.services.facecam_detector import (
    FaceSample,
    FacecamDetection,
    _analyze_samples,
    resolve_render_plan,
)
from app.services.facecam_layout import plan_layouts
from app.services.video_editor import _video_chain

REGION = {"x": 0.72, "y": 0.04, "w": 0.24, "h": 0.26}


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _samples(face_fn, count: int = 20) -> list[FaceSample]:
    return [FaceSample(t=float(i), faces=face_fn(i)) for i in range(count)]


def test_stable_face_in_bottom_left_is_gameplay_facecam():
    samples = _samples(lambda _i: [(0.22, 0.72, 0.08, 0.11)])
    detection = _analyze_samples(samples, width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_facecam"
    assert detection.detected is True
    region = detection.region
    assert region is not None
    # No corner assumption: the panel is where the face actually is.
    assert region["x"] < 0.35
    assert region["y"] > 0.4
    assert detection.detection_rate == pytest.approx(1.0)


def test_unstable_faces_are_treated_as_gameplay_only():
    positions = [
        (0.05, 0.10),
        (0.92, 0.15),
        (0.45, 0.88),
        (0.12, 0.55),
        (0.80, 0.80),
        (0.30, 0.20),
        (0.65, 0.35),
        (0.18, 0.90),
        (0.88, 0.60),
        (0.40, 0.05),
        (0.55, 0.70),
        (0.25, 0.40),
    ]
    samples = _samples(
        lambda i: [(positions[i][0], positions[i][1], 0.05, 0.07)],
        count=len(positions),
    )
    detection = _analyze_samples(samples, width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_only"
    assert detection.detected is False
    assert detection.region is None


def test_large_central_face_is_facecam_only():
    samples = _samples(lambda _i: [(0.50, 0.48, 0.34, 0.42)])
    detection = _analyze_samples(samples, width=1080, height=1920, method="mediapipe")

    assert detection.composition == "facecam_only"
    assert detection.region is not None


def test_two_stable_regions_are_multi_region():
    samples = _samples(lambda _i: [(0.18, 0.30, 0.07, 0.10), (0.82, 0.35, 0.07, 0.10)])
    detection = _analyze_samples(samples, width=2560, height=1440, method="mediapipe")

    assert detection.composition == "multi_region"
    assert len(detection.regions) >= 2
    xs = sorted(region["x"] for region in detection.regions[:2])
    assert xs[0] < 0.3 and xs[1] > 0.5


def test_no_detector_reports_unknown_and_keeps_manual_path():
    detection = _analyze_samples(
        [FaceSample(t=0.0, faces=[])],
        width=1920,
        height=1080,
        method="none",
    )
    assert detection.composition == "unknown"
    assert detection.notes


def test_tiled_detection_finds_small_offcentre_face():
    """A face below the full-frame detector's relative-size floor is still
    found by the overlapping tile pass, without assuming a corner."""
    np = pytest.importorskip("numpy")
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[600:660, 120:180] = 255  # small marker in the bottom-left quadrant

    class RelativeSizeDetector:
        method = "fake"

        def detect(self, image):
            height, width = image.shape[:2]
            mask = image.mean(axis=2) > 200
            if not mask.any():
                return []
            # Emulate the real detector's minimum relative face size: the
            # marker is too small in the full frame but large enough in a tile.
            if mask.sum() / float(width * height) < 0.006:
                return []
            ys, xs = np.nonzero(mask)
            return [
                (
                    float(xs.mean()) / width,
                    float(ys.mean()) / height,
                    0.1,
                    0.12,
                )
            ]

    faces = facecam_detector._detect_in_frame(RelativeSizeDetector(), frame)
    assert faces
    assert any(face[0] < 0.35 and face[1] > 0.6 for face in faces)


def test_low_confidence_character_like_detection_is_rejected():
    """A game character hump from the face model is not sufficient evidence."""
    samples = _samples(lambda _i: [(0.50, 0.45, 0.10, 0.13, 0.18)], count=20)
    detection = _analyze_samples(samples, width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_only"
    assert detection.detected is False
    assert detection.region is None


def test_single_frame_avatar_glitch_is_rejected():
    def faces(index):
        if index in (3, 9, 16):
            return [(0.78, 0.18, 0.07, 0.10, 0.95)]
        return []

    detection = _analyze_samples(_samples(faces), width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_only"
    assert detection.detected is False


def test_tiny_or_implausible_boxes_are_rejected():
    tiny = _samples(lambda _i: [(0.12, 0.80, 0.012, 0.02, 0.95)], count=20)
    assert _analyze_samples(tiny, width=640, height=360, method="mediapipe").detected is False

    logo_like = _samples(lambda _i: [(0.10, 0.50, 0.03, 0.30, 0.95)], count=20)
    assert (
        _analyze_samples(logo_like, width=1920, height=1080, method="mediapipe").detected is False
    )


def test_group_facecam_merges_nearby_faces_into_one_panel():
    faces = [(0.42, 0.72, 0.07, 0.10, 0.92), (0.55, 0.72, 0.07, 0.10, 0.90)]
    detection = _analyze_samples(_samples(lambda _i: faces), width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_facecam"
    assert len(detection.regions) == 1
    region = detection.region
    assert region is not None
    assert region["w"] > 0.24
    assert region["x"] <= 0.40
    assert region["x"] + region["w"] >= 0.58


def test_gradually_moving_facecam_is_tracked_and_covered():
    def faces(index):
        x = 0.28 + index * 0.008
        return [(x, 0.20, 0.07, 0.10, 0.93)]

    detection = _analyze_samples(_samples(faces), width=1920, height=1080, method="mediapipe")

    assert detection.composition == "gameplay_facecam"
    region = detection.region
    assert region is not None
    assert region["x"] <= 0.25
    assert region["x"] + region["w"] >= 0.46


def test_score_aware_nms_prefers_confident_detection():
    faces = [
        (0.50, 0.50, 0.10, 0.13, 0.95),
        (0.51, 0.50, 0.13, 0.15, 0.55),
    ]
    kept = facecam_detector._dedupe_faces(faces)
    assert len(kept) == 1
    assert kept[0][4] == pytest.approx(0.95)


def test_duplicate_frames_are_detected_once(monkeypatch, tmp_path):
    """Identical decoded frames reuse cached detector work."""
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    video = tmp_path / "static.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (640, 360))
    if not writer.isOpened():  # pragma: no cover - codec dependent
        pytest.skip("mp4v encoder unavailable")
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    frame[280:320, 80:120] = 255
    for _ in range(12):
        writer.write(frame)
    writer.release()

    class CountingDetector:
        method = "fake"
        calls = 0

        def detect_with_scores(self, image):
            type(self).calls += 1
            mask = image.mean(axis=2) > 200
            if not mask.any():
                return []
            ys, xs = np.nonzero(mask)
            return [
                facecam_detector.ScoredFace(
                    x=float(xs.mean()) / image.shape[1],
                    y=float(ys.mean()) / image.shape[0],
                    w=0.08,
                    h=0.12,
                    score=0.92,
                )
            ]

    monkeypatch.setattr(facecam_detector, "_Detector", lambda **_kwargs: CountingDetector())
    detection = facecam_detector.detect_facecam(
        video, width=640, height=360, duration=1.2, sample_frames=12
    )

    assert detection.detected is True
    # Full frame + four overlapping tiles, computed once for repeated frames.
    assert CountingDetector.calls == 5


def test_detection_cache_invalidates_when_backend_changes(monkeypatch):
    state = {
        "fingerprint": "source-fingerprint",
        "detector_signature": "backend-a",
        "detection": {"version": facecam_detector.DETECTOR_VERSION, "composition": "gameplay_only"},
    }
    monkeypatch.setattr(
        facecam_detector, "_current_detector_signature", lambda: "backend-a"
    )
    assert facecam_detector.detection_is_fresh(state, "source-fingerprint") is True

    monkeypatch.setattr(
        facecam_detector, "_current_detector_signature", lambda: "backend-b"
    )
    assert facecam_detector.detection_is_fresh(state, "source-fingerprint") is False


def test_default_selection_skips_dominant_face_region():
    """A region that leaves almost no gameplay must not be auto-applied."""
    evidence = {"detected": True, "confidence": 0.9, "detection_rate": 0.95}
    dominant = {
        **evidence,
        "composition": "gameplay_facecam",
        "region": {"x": 0.1, "y": 0.05, "w": 0.8, "h": 0.9},
    }
    assert facecam_detector.default_selection(dominant)["layout"] == "off"
    normal = {**evidence, "composition": "gameplay_facecam", "region": REGION}
    assert facecam_detector.default_selection(normal)["layout"] == "gameplay_facecam"


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def test_plans_exclude_facecam_and_fit_every_canvas():
    for canvas in ((1080, 1920), (1920, 1080), (1080, 1080)):
        plans = plan_layouts(
            source_width=1920,
            source_height=1080,
            facecam_region=REGION,
            canvas_width=canvas[0],
            canvas_height=canvas[1],
        )
        assert set(plans) == {"gameplay_only", "facecam_only", "gameplay_facecam"}

        gameplay = plans["gameplay_only"]
        base = gameplay["base_crop"]
        facecam = plans["gameplay_facecam"]["facecam_crop"]
        # The gameplay crop must not contain the facecam.
        assert (
            base["x"] + base["w"] <= facecam["x"]
            or facecam["x"] + facecam["w"] <= base["x"]
            or base["y"] + base["h"] <= facecam["y"]
            or facecam["y"] + facecam["h"] <= base["y"]
        )
        # And the crop must match the output aspect.
        assert base["w"] / base["h"] == pytest.approx(
            canvas[0] / canvas[1], rel=0.01
        )

        overlay = plans["gameplay_facecam"]["overlay"]
        assert overlay["x"] >= 0 and overlay["y"] >= 0
        assert overlay["x"] + overlay["w"] <= canvas[0]
        assert overlay["y"] + overlay["h"] <= canvas[1]
        assert overlay["w"] / overlay["h"] == pytest.approx(
            facecam["w"] / facecam["h"], rel=0.02
        )


def test_plan_clamps_out_of_bounds_manual_region():
    plans = plan_layouts(
        source_width=1920,
        source_height=1080,
        facecam_region={"x": 0.95, "y": 0.95, "w": 0.4, "h": 0.4},
        canvas_width=1080,
        canvas_height=1920,
    )
    base = plans["gameplay_facecam"]["base_crop"]
    assert base["x"] >= 0 and base["y"] >= 0
    assert base["x"] + base["w"] <= 1920
    assert base["y"] + base["h"] <= 1080


def test_overlay_positions_are_respected():
    kwargs = dict(
        source_width=1920,
        source_height=1080,
        facecam_region=REGION,
        canvas_width=1080,
        canvas_height=1920,
    )
    top_left = plan_layouts(**kwargs, position="top-left")["gameplay_facecam"]["overlay"]
    bottom_right = plan_layouts(**kwargs, position="bottom-right")["gameplay_facecam"]["overlay"]
    assert top_left["x"] < bottom_right["x"]
    assert top_left["y"] < bottom_right["y"]


# ---------------------------------------------------------------------------
# Render chain
# ---------------------------------------------------------------------------


def _plan_for(layout: str) -> dict:
    return plan_layouts(
        source_width=1920,
        source_height=1080,
        facecam_region=REGION,
        canvas_width=1080,
        canvas_height=1920,
    )[layout]


def test_gameplay_facecam_chain_crops_and_overlays():
    plan = _plan_for("gameplay_facecam")
    chain = _video_chain(
        source_width=1920,
        source_height=1080,
        duration=30.0,
        reframe=ReframePlan(layout="facecam"),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        out_width=1080,
        out_height=1920,
        facecam_plan=plan,
    )
    assert "[0:v]split=2" in chain
    assert "overlay=" in chain
    assert f"crop={plan['base_crop']['w']}:{plan['base_crop']['h']}" in chain
    assert f"crop={plan['facecam_crop']['w']}:{plan['facecam_crop']['h']}" in chain
    assert chain.endswith("[v]")


def test_gameplay_only_chain_has_no_overlay():
    plan = _plan_for("gameplay_only")
    chain = _video_chain(
        source_width=1920,
        source_height=1080,
        duration=30.0,
        reframe=ReframePlan(layout="facecam"),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        out_width=1080,
        out_height=1920,
        facecam_plan=plan,
    )
    assert "overlay=" not in chain
    assert "split=2" not in chain
    assert f"crop={plan['base_crop']['w']}:{plan['base_crop']['h']}" in chain


def test_facecam_only_chain_uses_facecam_crop():
    plan = _plan_for("facecam_only")
    chain = _video_chain(
        source_width=1920,
        source_height=1080,
        duration=30.0,
        reframe=ReframePlan(layout="facecam"),
        zoom=False,
        zoom_amount=0.0,
        fps=30,
        ass_filename="captions.ass",
        split_layout=False,
        out_width=1080,
        out_height=1920,
        facecam_plan=plan,
    )
    assert f"crop={plan['base_crop']['w']}:{plan['base_crop']['h']}" in chain
    assert "overlay=" not in chain


# ---------------------------------------------------------------------------
# Settings / resolution
# ---------------------------------------------------------------------------


def test_render_settings_accept_facecam_fields():
    settings = RenderSettings(
        facecam_layout="gameplay_facecam",
        facecam_region={"x": 0.7, "y": 0.1, "w": 0.25, "h": 0.25},
        facecam_position="bottom-right",
        facecam_scale=1.3,
    )
    assert settings.facecam_layout == "gameplay_facecam"
    assert settings.facecam_region is not None
    assert settings.facecam_position == "bottom-right"


def test_facecam_selection_region_is_clamped():
    selection = FacecamSelectionUpdate(
        layout="gameplay_facecam",
        region={"x": 0.95, "y": 0.95, "w": 0.4, "h": 0.4},
    )
    assert selection.region is not None
    assert selection.region.x + selection.region.w <= 1.0
    assert selection.region.y + selection.region.h <= 1.0


def test_resolve_render_plan_auto_inherits_project_selection():
    state = {
        "detection": {
            "composition": "gameplay_facecam",
            "region": REGION,
            "detected": True,
            "confidence": 0.9,
            "detection_rate": 0.95,
        },
        "selection": {"layout": "gameplay_facecam", "region": REGION, "scale": 1.0},
    }
    plan = resolve_render_plan(
        {"facecam_layout": "auto"},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    assert plan is not None
    assert plan["layout"] == "gameplay_facecam"


def test_resolve_render_plan_inherits_project_scale_when_unset():
    state = {
        "detection": {
            "composition": "gameplay_facecam",
            "region": REGION,
            "detected": True,
            "confidence": 0.9,
            "detection_rate": 0.95,
        },
        "selection": {"layout": "gameplay_facecam", "region": REGION, "scale": 1.4},
    }
    inherited = resolve_render_plan(
        {"facecam_layout": "auto"},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    explicit = resolve_render_plan(
        {"facecam_layout": "auto", "facecam_scale": 1.0},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    assert inherited is not None and explicit is not None
    assert inherited["overlay"]["w"] > explicit["overlay"]["w"]


def test_resolve_render_plan_off_keeps_existing_workflow():
    state = {"detection": {"composition": "gameplay_facecam", "region": REGION}}
    assert (
        resolve_render_plan(
            {"facecam_layout": "off"},
            state,
            source_width=1920,
            source_height=1080,
            canvas_width=1080,
            canvas_height=1920,
        )
        is None
    )


def test_resolve_render_plan_honours_auto_process_facecam_master_switch():
    # The Minimal preset disables facecam through this flag while leaving the
    # layout at "auto". A stale project selection must not override it.
    state = {
        "detection": {
            "composition": "gameplay_facecam",
            "region": REGION,
            "detected": True,
            "confidence": 0.9,
            "detection_rate": 0.95,
        },
        "selection": {"layout": "gameplay_facecam", "region": REGION, "scale": 1.0},
    }
    plan = resolve_render_plan(
        {"facecam_enabled": False, "facecam_layout": "auto"},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    assert plan is None


def test_auto_process_preset_cannot_force_weak_detected_region():
    state = {
        "detection": {
            "composition": "gameplay_facecam",
            "region": REGION,
            "detected": True,
            "confidence": 0.18,
            "detection_rate": 0.9,
        },
        "selection": {"layout": "auto", "region": None, "source": "auto"},
    }
    # Gaming preset sets an explicit layout but supplies no manual region.
    plan = resolve_render_plan(
        {"facecam_enabled": True, "facecam_layout": "gameplay_facecam"},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    assert plan is None


def test_explicit_manual_region_still_overrides_weak_detection():
    state = {
        "detection": {
            "composition": "gameplay_only",
            "region": None,
            "detected": False,
            "confidence": 0.0,
            "detection_rate": 0.0,
        },
        "selection": {
            "layout": "gameplay_facecam",
            "region": REGION,
            "source": "manual",
            "scale": 1.0,
        },
    }
    plan = resolve_render_plan(
        {"facecam_layout": "gameplay_facecam"},
        state,
        source_width=1920,
        source_height=1080,
        canvas_width=1080,
        canvas_height=1920,
    )
    assert plan is not None


# ---------------------------------------------------------------------------
# API round-trip
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _make_project(source: Path, *, width: int = 1920, height: int = 1080) -> str:
    init_db()
    with session_scope() as db:
        project = Project(
            title=f"Facecam API {uuid.uuid4().hex[:6]}",
            status="READY",
            source_path=str(source),
            width=width,
            height=height,
            duration=90.0,
            has_audio=True,
        )
        db.add(project)
        db.flush()
        return project.id


def _fake_detection(composition: str = "gameplay_facecam", region=REGION):
    def _detect(*_args, **_kwargs):
        return FacecamDetection(
            composition=composition,
            detected=composition != "gameplay_only",
            region=region if composition != "gameplay_only" else None,
            regions=[{**region, "confidence": 0.9}] if region else [],
            confidence=0.9,
            method="mediapipe",
            sampled_frames=24,
            detection_rate=0.95,
            width=1920,
            height=1080,
            duration=90.0,
            notes=["test detection"],
            analyzed_at="2026-01-01T00:00:00+00:00",
        )

    return _detect


def test_facecam_api_get_patch_and_redetect(client, monkeypatch, tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"fake video bytes")
    project_id = _make_project(source)

    monkeypatch.setattr(facecam_detector, "detect_facecam", _fake_detection())

    first = client.get(f"/api/projects/{project_id}/facecam")
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["detection"]["composition"] == "gameplay_facecam"
    assert payload["selection"]["layout"] == "gameplay_facecam"
    assert set(payload["plans"]) == {"gameplay_only", "facecam_only", "gameplay_facecam"}

    patched = client.patch(
        f"/api/projects/{project_id}/facecam",
        json={
            "layout": "gameplay_facecam",
            "region": {"x": 0.6, "y": 0.05, "w": 0.3, "h": 0.3},
            "position": "bottom-left",
            "scale": 1.25,
        },
    )
    assert patched.status_code == 200, patched.text
    selection = patched.json()["selection"]
    assert selection["position"] == "bottom-left"
    assert selection["scale"] == 1.25
    assert selection["region"]["x"] == 0.6

    # Persisted across a fresh GET.
    again = client.get(f"/api/projects/{project_id}/facecam").json()
    assert again["selection"]["position"] == "bottom-left"
    assert again["selection"]["scale"] == 1.25

    # A forced re-detect keeps an explicit manual choice.
    redetected = client.post(f"/api/projects/{project_id}/facecam/detect")
    assert redetected.status_code == 200
    assert redetected.json()["selection"]["layout"] == "gameplay_facecam"
    assert redetected.json()["selection"]["position"] == "bottom-left"


def test_facecam_patch_requires_region_for_layout(client, monkeypatch, tmp_path):
    source = tmp_path / "gameplay.mp4"
    source.write_bytes(b"fake video bytes")
    project_id = _make_project(source)
    monkeypatch.setattr(
        facecam_detector,
        "detect_facecam",
        _fake_detection(composition="gameplay_only", region=None),
    )

    response = client.patch(
        f"/api/projects/{project_id}/facecam",
        json={"layout": "gameplay_facecam"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "FACECAM_REGION_REQUIRED"


def test_facecam_api_rejects_unknown_fields(client, monkeypatch, tmp_path):
    source = tmp_path / "source2.mp4"
    source.write_bytes(b"fake video bytes")
    project_id = _make_project(source)
    monkeypatch.setattr(facecam_detector, "detect_facecam", _fake_detection())

    response = client.patch(
        f"/api/projects/{project_id}/facecam",
        json={"layout": "gameplay_facecam", "bogus": True},
    )
    assert response.status_code == 422
