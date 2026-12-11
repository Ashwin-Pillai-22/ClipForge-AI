"""Auto process & publish orchestration.

One durable :class:`AutoProcessRun` drives a project through clip generation,
captions, rendering, metadata, validation, optional approval and publishing.
Every clip has its own state row and its own render/publish jobs, so a failure
on one clip never blocks the others.

The scheduler is deliberately thin: it polls active runs, advances each clip by
one stage and persists everything. Render work still goes through the existing
single-lane job queue, metadata through :mod:`app.services.metadata_generator`,
and uploads through :mod:`app.services.publishing.service`. No new auth path,
no second renderer.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.db.models import (
    AutoProcessClip,
    AutoProcessRun,
    Clip,
    Job,
    Project,
    PublishJob,
    utcnow,
)
from app.db.session import session_scope
from app.schemas.auto_process import (
    AutoProcessClipOut,
    AutoProcessConfig,
    AutoProcessMetadataUpdate,
    AutoProcessRunOut,
    PublishClipRequest,
)
from app.schemas.publishing import (
    YOUTUBE_CATEGORY_IDS,
    InstagramMetadata,
    PublishRequest,
    YouTubeMetadata,
)
from app.services.media_urls import clip_thumbnail_url, clip_video_url
from app.services.metadata_generator import get_metadata_service, parse_metadata
from app.services.publishing import mapping
from app.services.publishing import media as publish_media
from app.services.publishing import service as publish_service
from app.workers.runtime import get_queue

logger = get_logger("services.auto_process")

ACTIVE_RUN_STATES = ("QUEUED", "ANALYZING", "PROCESSING", "WAITING_APPROVAL")
TERMINAL_RUN_STATES = ("COMPLETED", "FAILED", "CANCELLED")
TERMINAL_CLIP_STATES = ("COMPLETED", "FAILED", "CANCELLED")
CHANNEL_TERMINAL = ("SAVED", "PUBLISHED", "FAILED", "SKIPPED", "DISABLED")
ACTIVE_JOB_STATES = ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")

# The five caption animation styles exposed by the panel map onto the existing
# subtitle reveal modes. ``caption_mode`` decides whether the line grows word by
# word or is visible immediately, ``caption_animation`` picks the per-event
# entrance animation.
ANIMATION_MAP: dict[str, tuple[str, str]] = {
    "word_highlight": ("word", "pop"),
    "karaoke": ("sentence", "fade"),
    "pop_up": ("word", "scale"),
    "static": ("sentence", "none"),
    "dynamic_emphasis": ("word", "bounce"),
}

# Presets are small, explicit overrides on top of an existing config. They
# reuse the renderer, caption generator and facecam planner instead of adding
# parallel effect pipelines.
PRESET_OVERRIDES: dict[str, dict[str, dict[str, Any]]] = {
    "viral_shorts": {
        "caption": {"preset": "bold_viral", "animation": "dynamic_emphasis", "position": "lower_middle", "uppercase": True},
        "render": {"remove_dead_air": True, "zoom": True, "zoom_amount": 0.05, "facecam_enabled": True},
        "youtube": {"destination": "shorts", "auto_metadata": True},
    },
    "gaming": {
        "caption": {"preset": "bold_viral", "animation": "word_highlight", "position": "lower_middle"},
        "render": {"facecam_enabled": True, "facecam_layout": "gameplay_facecam", "facecam_position": "auto", "zoom": True, "zoom_amount": 0.03},
        "youtube": {"destination": "shorts", "auto_metadata": True, "category_id": "20"},
    },
    "podcast": {
        "caption": {"preset": "modern_podcast", "animation": "karaoke", "position": "lower_middle", "uppercase": False},
        "render": {"facecam_enabled": True, "facecam_layout": "gameplay_facecam", "remove_dead_air": True, "zoom": False},
        "youtube": {"destination": "regular", "auto_metadata": True, "category_id": "22"},
    },
    "minimal": {
        "caption": {"preset": "minimal", "animation": "static", "position": "lower_middle", "uppercase": False},
        "render": {"facecam_enabled": False, "remove_dead_air": False, "zoom": False},
        "youtube": {"destination": "regular", "auto_metadata": True},
    },
}


def apply_editing_preset(config: AutoProcessConfig, preset: str | None) -> AutoProcessConfig:
    """Return a validated config with a named preset applied.

    ``custom`` and unknown values leave the config untouched, so user-edited
    settings are never silently overwritten.
    """

    data = config.model_dump()
    for section, values in PRESET_OVERRIDES.get(preset or "", {}).items():
        data[section].update(values)
    data["editing_preset"] = preset if preset in PRESET_OVERRIDES else "custom"
    return AutoProcessConfig.model_validate(data)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Config -> render settings
# ---------------------------------------------------------------------------


def build_render_settings(clip: Clip, config: AutoProcessConfig) -> dict[str, Any]:
    """Merge the panel config onto the clip's existing render payload.

    The aspect ratio chosen while clipping is preserved unless the panel
    explicitly overrides it, so previews and renders keep the same canvas.
    """
    base = dict(clip.render_settings_json or {})
    caption = config.caption
    render = config.render
    aspect = render.aspect_ratio or str(base.get("aspect_ratio") or "9:16")
    mode, animation = ANIMATION_MAP.get(caption.animation, ("word", "pop"))
    return {
        **base,
        "aspect_ratio": aspect,
        "captions_enabled": bool(caption.enabled and render.burn_captions),
        "caption_preset": caption.preset,
        "custom_caption_style": True,
        "caption_font": caption.font,
        "caption_size": caption.size,
        "text_color": caption.text_color,
        "highlight_color": caption.highlight_color,
        "caption_position": caption.position,
        "outline_color": caption.outline_color,
        "outline_width": caption.outline_width if caption.outline else 0,
        "uppercase": caption.uppercase,
        "caption_background": caption.background,
        "caption_background_color": caption.background_color,
        "caption_shadow": caption.shadow,
        "caption_animation": animation,
        "caption_mode": mode,
        # Explicit panel choices always win over automatic mood styling.
        "mood_mode": "off",
        "mood_styling": False,
        "caption_mood": None,
        "output_resolution": render.resolution,
        "video_crf": render.quality,
        "music_track": render.music_track or None,
        "music_volume": render.music_volume,
        "normalize_audio": render.normalize_audio,
        # The renderer ignores these when no facecam is detected, so there is
        # never an empty facecam layout.
        "facecam_enabled": render.facecam_enabled,
        "reframe_mode": str(base.get("reframe_mode") or "auto"),
        "facecam_layout": render.facecam_layout,
        "facecam_position": render.facecam_position,
        "zoom": render.zoom,
        "zoom_amount": render.zoom_amount,
        "remove_dead_air": render.remove_dead_air,
        "dead_air_threshold_sec": render.dead_air_threshold_sec,
    }


# ---------------------------------------------------------------------------
# Metadata payloads
# ---------------------------------------------------------------------------


def build_platform_metadata(
    clip: Clip, config: AutoProcessConfig
) -> tuple[dict[str, Any], dict[str, Any]]:
    base_youtube = mapping.default_youtube_metadata(clip)
    base_instagram = mapping.default_instagram_metadata(clip)

    category = config.youtube.category_id
    if category not in YOUTUBE_CATEGORY_IDS:
        category = base_youtube.category_id
    youtube_title = (config.youtube.title.strip() or base_youtube.title)[:100]
    youtube = YouTubeMetadata(
        title=youtube_title,
        display_title=youtube_title or base_youtube.display_title,
        description=config.youtube.description.strip() or base_youtube.description,
        tags=[*config.youtube.tags, *config.youtube.keywords, *base_youtube.tags],
        category_id=category,
        privacy_status=config.youtube.visibility,
        made_for_kids=config.youtube.made_for_kids,
        use_custom_thumbnail=config.youtube.use_custom_thumbnail,
    )
    instagram = InstagramMetadata(
        caption=config.instagram.caption.strip() or base_instagram.caption,
        display_title=base_instagram.display_title,
        hashtags=[*config.instagram.hashtags, *base_instagram.hashtags],
        mentions=[*config.instagram.mentions, *base_instagram.mentions],
        share_to_feed=config.instagram.share_to_feed,
    )
    return youtube.model_dump(mode="json"), instagram.model_dump(mode="json")


def _youtube_payload(row: AutoProcessClip, clip: Clip) -> YouTubeMetadata:
    raw = dict(row.youtube_metadata_json or {})
    if raw:
        return YouTubeMetadata.model_validate(raw)
    return mapping.default_youtube_metadata(clip)


def _instagram_payload(row: AutoProcessClip, clip: Clip) -> InstagramMetadata:
    raw = dict(row.instagram_metadata_json or {})
    if raw:
        return InstagramMetadata.model_validate(raw)
    return mapping.default_instagram_metadata(clip)


# ---------------------------------------------------------------------------
# Clip selection / run creation
# ---------------------------------------------------------------------------


def _select_clips(db: Session, project_id: str, config: AutoProcessConfig) -> list[Clip]:
    if config.clip_ids:
        rows = db.execute(
            select(Clip).where(Clip.id.in_(config.clip_ids), Clip.project_id == project_id)
        ).scalars().all()
        by_id = {clip.id: clip for clip in rows}
        return [by_id[clip_id] for clip_id in config.clip_ids if clip_id in by_id]
    return list(
        db.execute(
            select(Clip)
            .where(Clip.project_id == project_id, Clip.status != "REJECTED")
            .order_by(Clip.composite_score.desc(), Clip.created_at.asc())
            .limit(config.max_clips)
        ).scalars().all()
    )


def _snapshot_clips(db: Session, run: AutoProcessRun, config: AutoProcessConfig) -> int:
    clips = _select_clips(db, run.project_id, config)
    existing = {row.clip_id for row in run.clips}
    added = 0
    for position, clip in enumerate(clips):
        if clip.id in existing:
            continue
        db.add(
            AutoProcessClip(
                run_id=run.id,
                clip_id=clip.id,
                position=position,
                status="PENDING",
                stage="PENDING",
                progress=0.0,
                message="Queued for auto processing",
                caption_status="PENDING" if config.caption.enabled else "DISABLED",
                render_status="PENDING",
                metadata_status="PENDING",
                youtube_status="PENDING" if config.youtube.enabled else "DISABLED",
                instagram_status="PENDING" if config.instagram.enabled else "DISABLED",
                render_settings_json=build_render_settings(clip, config),
                youtube_metadata_json={},
                instagram_metadata_json={},
            )
        )
        added += 1
    run.total_clips = len(clips)
    return added


def _active_analysis_job(db: Session, project_id: str) -> Job | None:
    return db.execute(
        select(Job)
        .where(Job.project_id == project_id, Job.kind == "analyze", Job.status.in_(ACTIVE_JOB_STATES))
        .order_by(Job.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def create_run(db: Session, project: Project, config: AutoProcessConfig) -> AutoProcessRun:
    active = db.execute(
        select(AutoProcessRun)
        .where(
            AutoProcessRun.project_id == project.id,
            AutoProcessRun.status.in_(ACTIVE_RUN_STATES),
        )
        .order_by(AutoProcessRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if active is not None:
        raise ConflictError(
            "An auto process run is already active for this project.",
            hint="Open the auto process dashboard to follow it, or cancel it first.",
            code="AUTO_PROCESS_ACTIVE",
        )

    if not project.source_path or not Path(project.source_path).exists():
        raise ValidationError(
            "The project source is missing, so it cannot be auto processed.",
            hint="Upload the source video again.",
            code="SOURCE_MISSING",
        )

    run = AutoProcessRun(
        project_id=project.id,
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Preparing auto process",
        config_json=config.model_dump(mode="json"),
        summary_json={},
    )
    db.add(run)
    db.flush()

    clips = _select_clips(db, project.id, config)
    if clips:
        _snapshot_clips(db, run, config)
        run.status = "PROCESSING"
        run.stage = "PROCESSING"
        run.started_at = utcnow()
        run.message = f"Processing {len(clips)} clip(s)"
    else:
        job = _active_analysis_job(db, project.id)
        if job is None:
            job = Job(
                project_id=project.id,
                kind="analyze",
                status="QUEUED",
                stage="QUEUED",
                progress=0.0,
                message="Queued by auto process",
                payload_json={},
            )
            db.add(job)
            db.flush()
            project.status = "QUEUED"
            project.error = None
        run.status = "ANALYZING"
        run.stage = "ANALYZING"
        run.analysis_job_id = job.id
        run.started_at = utcnow()
        run.message = "Analyzing source to generate clips"

    db.commit()
    db.refresh(run)
    get_queue().notify()
    notify()
    return run


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def _clip_out(row: AutoProcessClip, clip: Clip | None) -> AutoProcessClipOut:
    clip_title = clip.title if clip is not None else "Deleted clip"
    return AutoProcessClipOut(
        id=row.id,
        run_id=row.run_id,
        clip_id=row.clip_id,
        position=row.position,
        clip_title=clip_title,
        clip_duration=float(clip.duration or 0.0) if clip is not None else 0.0,
        clip_thumbnail_url=(
            clip_thumbnail_url(clip) if clip is not None and clip.thumbnail_path else None
        ),
        clip_video_url=(
            clip_video_url(clip) if clip is not None and clip.output_path else None
        ),
        status=row.status,  # type: ignore[arg-type]
        stage=row.stage,
        progress=row.progress,
        message=row.message,
        error=row.error,
        error_code=row.error_code,
        hint=row.hint,
        caption_status=row.caption_status,  # type: ignore[arg-type]
        render_status=row.render_status,  # type: ignore[arg-type]
        metadata_status=row.metadata_status,  # type: ignore[arg-type]
        youtube_status=row.youtube_status,  # type: ignore[arg-type]
        instagram_status=row.instagram_status,  # type: ignore[arg-type]
        render_job_id=row.render_job_id,
        youtube_job_id=row.youtube_job_id,
        instagram_job_id=row.instagram_job_id,
        youtube_metadata=dict(row.youtube_metadata_json or {}),
        instagram_metadata=dict(row.instagram_metadata_json or {}),
        render_settings=dict(row.render_settings_json or {}),
        attempts=row.attempts,
        can_retry=row.status in ("FAILED", "CANCELLED"),
        can_rerender=row.status not in ("RENDERING", "PUBLISHING") and not _publish_active(row),
        can_edit_metadata=row.metadata_status == "COMPLETED" and row.status != "RENDERING",
        can_publish=(
            clip is not None
            and clip.status == "COMPLETED"
            and row.status in ("WAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED")
            and not _publish_active(row)
        ),
        can_approve=row.status == "WAITING_APPROVAL",
        approved_at=_aware(row.approved_at),
        published_at=_aware(row.published_at),
        finished_at=_aware(row.finished_at),
    )


def _publish_active(row: AutoProcessClip) -> bool:
    return row.status == "PUBLISHING" and not all(
        status in CHANNEL_TERMINAL
        for status in (row.youtube_status, row.instagram_status)
    )


def serialize_run(db: Session, run: AutoProcessRun) -> AutoProcessRunOut:
    project = db.get(Project, run.project_id)
    rows = sorted(run.clips, key=lambda item: item.position)
    clips: list[AutoProcessClipOut] = []
    for row in rows:
        clips.append(_clip_out(row, db.get(Clip, row.clip_id)))
    return AutoProcessRunOut(
        id=run.id,
        project_id=run.project_id,
        project_title=project.title if project is not None else "",
        status=run.status,  # type: ignore[arg-type]
        stage=run.stage,
        progress=run.progress,
        message=run.message,
        error=run.error,
        error_code=run.error_code,
        hint=run.hint,
        config=dict(run.config_json or {}),
        summary=dict(run.summary_json or {}),
        total_clips=run.total_clips,
        completed_clips=run.completed_clips,
        failed_clips=run.failed_clips,
        cancel_requested=bool(run.cancel_requested),
        clips=clips,
        created_at=_aware(run.created_at) or utcnow(),
        updated_at=_aware(run.updated_at) or utcnow(),
        started_at=_aware(run.started_at),
        finished_at=_aware(run.finished_at),
    )


# ---------------------------------------------------------------------------
# Stage machine
# ---------------------------------------------------------------------------


def _fail_row(row: AutoProcessClip, message: str, code: str = "AUTO_PROCESS_FAILED", hint: str | None = None) -> None:
    row.status = "FAILED"
    row.stage = "FAILED"
    row.progress = 100.0
    row.error = (message or "Auto process failed.")[:2000]
    row.error_code = code
    row.hint = hint
    row.finished_at = utcnow()


def _cancel_row(row: AutoProcessClip, reason: str = "Cancelled") -> None:
    row.status = "CANCELLED"
    row.stage = "CANCELLED"
    row.progress = 100.0
    row.message = reason
    row.finished_at = utcnow()


def _start_render(db: Session, run: AutoProcessRun, row: AutoProcessClip, clip: Clip, config: AutoProcessConfig) -> None:
    settings_dict = dict(row.render_settings_json or build_render_settings(clip, config))
    row.render_settings_json = settings_dict
    clip.status = "APPROVED"
    clip.render_error = None

    job = Job(
        project_id=clip.project_id,
        kind="render",
        status="QUEUED",
        stage="QUEUED",
        progress=0.0,
        message="Queued clip render",
        payload_json={
            "clip_ids": [clip.id],
            "render_settings": settings_dict,
            "music_track": settings_dict.get("music_track"),
        },
    )
    db.add(job)
    db.flush()

    row.render_job_id = job.id
    row.render_status = "RUNNING"
    row.caption_status = "RUNNING" if settings_dict.get("captions_enabled", True) else "DISABLED"
    row.status = "RENDERING"
    row.stage = "RENDERING"
    row.progress = 5.0
    row.message = "Rendering clip"
    row.attempts += 1
    row.error = None
    row.error_code = None
    row.hint = None
    row.finished_at = None

    project = db.get(Project, clip.project_id)
    if project is not None:
        project.status = "QUEUED"
        project.error = None
    get_queue().notify()


def _check_render(db: Session, row: AutoProcessClip, clip: Clip) -> None:
    job = db.get(Job, row.render_job_id) if row.render_job_id else None
    if job is None:
        _fail_row(
            row,
            "The render job for this clip no longer exists.",
            "RENDER_JOB_MISSING",
            "Use Re-render to queue it again.",
        )
        return

    if job.status in ("FAILED", "CANCELLED"):
        row.render_status = "FAILED"
        _fail_row(
            row,
            job.error or "The render failed.",
            job.error_code or "RENDER_FAILED",
            job.hint,
        )
        return

    if job.status == "COMPLETED":
        if clip.status != "COMPLETED" or not clip.output_path:
            row.render_status = "FAILED"
            _fail_row(
                row,
                clip.render_error or "The render finished but no output was saved.",
                "RENDER_OUTPUT_MISSING",
                "Try re-rendering the clip.",
            )
            return
        row.render_status = "COMPLETED"
        row.caption_status = "COMPLETED" if row.caption_status == "RUNNING" else row.caption_status
        row.status = "METADATA"
        row.stage = "METADATA"
        row.progress = 45.0
        row.message = "Render complete; preparing metadata"
        return

    row.progress = max(row.progress, min(40.0, 5.0 + float(job.progress or 0.0) * 0.35))
    row.message = job.message or "Rendering clip"


def _advance_metadata(db: Session, row: AutoProcessClip, clip: Clip, config: AutoProcessConfig) -> None:
    parsed = parse_metadata(dict(clip.upload_metadata_json or {}))
    status = clip.metadata_status or "NONE"

    if status == "COMPLETED" and parsed is not None:
        if not row.youtube_metadata_json and not row.instagram_metadata_json:
            youtube, instagram = build_platform_metadata(clip, config)
            row.youtube_metadata_json = youtube
            row.instagram_metadata_json = instagram
        row.metadata_status = "COMPLETED"
        row.status = "VALIDATION"
        row.stage = "VALIDATION"
        row.progress = 60.0
        row.message = "Metadata ready; validating platforms"
        return

    if status == "GENERATING":
        row.metadata_status = "RUNNING"
        row.message = "Generating AI metadata"
        return

    if status == "FAILED":
        row.metadata_status = "FAILED"
        _fail_row(
            row,
            clip.metadata_error or "AI metadata generation failed.",
            "METADATA_FAILED",
            "Edit the metadata manually or retry this clip.",
        )
        return

    result = get_metadata_service().start_for_clip(clip.id, platform="youtube_shorts")
    if result == "missing":
        row.metadata_status = "FAILED"
        _fail_row(
            row,
            "The clip disappeared while generating metadata.",
            "CLIP_MISSING",
        )
        return
    row.metadata_status = "RUNNING"
    row.message = "Generating AI metadata"


def _advance_validation(db: Session, row: AutoProcessClip, clip: Clip, config: AutoProcessConfig) -> None:
    publishing = config.publishing
    enabled = [
        platform
        for platform, on in (("youtube", config.youtube.enabled), ("instagram", config.instagram.enabled))
        if on
    ]

    if publishing.mode == "save_only":
        for platform in enabled:
            setattr(row, f"{platform}_status", "SAVED")
        for platform in ("youtube", "instagram"):
            if platform not in enabled:
                setattr(row, f"{platform}_status", "SKIPPED")
        row.status = "COMPLETED"
        row.stage = "COMPLETED"
        row.progress = 100.0
        row.message = "Rendered and saved. Publishing was not requested."
        row.finished_at = utcnow()
        return

    if not enabled:
        _fail_row(
            row,
            "No platform is enabled, so there is nothing to publish.",
            "NO_PLATFORMS_ENABLED",
            "Enable YouTube Shorts or Instagram Reels, or switch to save-only.",
        )
        return

    errors: list[str] = []
    for platform in enabled:
        if getattr(row, f"{platform}_status") in CHANNEL_TERMINAL:
            continue
        compatibility = publish_media.check_platform(clip, platform)
        if not compatibility.ok:
            setattr(row, f"{platform}_status", "FAILED")
            errors.append(f"{platform.title()}: {' '.join(compatibility.errors)}")
            continue
        if (
            platform == "youtube"
            and config.youtube.visibility == "public"
            and not (publishing.confirm_public or row.publish_confirmed)
        ):
            setattr(row, f"{platform}_status", "FAILED")
            errors.append(
                "YouTube: public uploads need explicit confirmation. Set confirm_public or use private/unlisted."
            )
            continue
        setattr(row, f"{platform}_status", "READY")

    for platform in ("youtube", "instagram"):
        if platform not in enabled:
            setattr(row, f"{platform}_status", "SKIPPED")

    ready = [platform for platform in enabled if getattr(row, f"{platform}_status") == "READY"]
    if not ready:
        _fail_row(
            row,
            "; ".join(errors) or "No platform accepted this clip.",
            "PLATFORM_INCOMPATIBLE",
            "Fix the reported issue, or save the clip without publishing.",
        )
        return

    if errors:
        row.message = "; ".join(errors)[:500]

    if publishing.require_approval and row.approved_at is None:
        row.status = "WAITING_APPROVAL"
        row.stage = "WAITING_APPROVAL"
        row.progress = 70.0
        row.message = "Waiting for approval before publishing"
        return

    row.status = "PUBLISHING"
    row.stage = "PUBLISHING"
    row.progress = 75.0
    row.message = "Publishing"


def _enqueue_platform(
    db: Session,
    row: AutoProcessClip,
    clip: Clip,
    config: AutoProcessConfig,
    platform: str,
) -> None:
    if platform == "youtube":
        request = PublishRequest(
            platforms=["youtube"],
            youtube=_youtube_payload(row, clip),
            confirm_public=bool(config.publishing.confirm_public or row.publish_confirmed),
        )
    else:
        request = PublishRequest(
            platforms=["instagram"],
            instagram=_instagram_payload(row, clip),
            confirm_public=bool(config.publishing.confirm_public or row.publish_confirmed),
        )

    try:
        jobs = publish_service.enqueue_publish(db, clip, request)
    except AppError as exc:
        setattr(row, f"{platform}_status", "FAILED")
        message = exc.message
        hint = getattr(exc, "hint", None)
        if row.error is None:
            row.error = f"{platform.title()}: {message}"[:2000]
            row.error_code = getattr(exc, "code", None) or "PUBLISH_ENQUEUE_FAILED"
            row.hint = hint
        return

    if not jobs:
        setattr(row, f"{platform}_status", "FAILED")
        return
    job = jobs[0]
    setattr(row, f"{platform}_job_id", job.id)
    if job.status == "PUBLISHED":
        setattr(row, f"{platform}_status", "PUBLISHED")
        row.published_at = row.published_at or utcnow()
    elif job.status in ("FAILED", "CANCELLED"):
        setattr(row, f"{platform}_status", "FAILED")
    else:
        setattr(row, f"{platform}_status", "RUNNING")


def _advance_publishing(db: Session, row: AutoProcessClip, clip: Clip, config: AutoProcessConfig) -> None:
    enabled = [
        platform
        for platform, on in (("youtube", config.youtube.enabled), ("instagram", config.instagram.enabled))
        if on
    ]
    if not enabled:
        _fail_row(row, "No platform is enabled, so there is nothing to publish.", "NO_PLATFORMS_ENABLED")
        return

    for platform in enabled:
        status = getattr(row, f"{platform}_status")
        if status in CHANNEL_TERMINAL:
            continue
        job_id = getattr(row, f"{platform}_job_id")
        if not job_id:
            if status in ("READY", "PENDING"):
                _enqueue_platform(db, row, clip, config, platform)
            else:
                setattr(row, f"{platform}_status", "FAILED")
            continue

        job = db.get(PublishJob, job_id)
        if job is None:
            setattr(row, f"{platform}_status", "FAILED")
            continue
        if job.status == "PUBLISHED":
            setattr(row, f"{platform}_status", "PUBLISHED")
            row.published_at = row.published_at or utcnow()
        elif job.status in ("FAILED", "CANCELLED"):
            setattr(row, f"{platform}_status", "FAILED")
            if row.error is None:
                row.error = f"{platform.title()}: {job.error or 'Publishing failed.'}"[:2000]
                row.error_code = job.error_code or "PUBLISH_FAILED"
                row.hint = job.hint
        else:
            setattr(row, f"{platform}_status", "RUNNING")

    statuses = [getattr(row, f"{platform}_status") for platform in enabled]
    if not all(status in CHANNEL_TERMINAL for status in statuses):
        done = sum(1 for status in statuses if status in CHANNEL_TERMINAL)
        row.progress = min(95.0, 75.0 + (done / max(1, len(statuses))) * 20.0)
        row.message = "Publishing to " + ", ".join(
            platform.title() for platform in enabled if getattr(row, f"{platform}_status") not in CHANNEL_TERMINAL
        )
        return

    successes = [status for status in statuses if status in ("PUBLISHED", "SAVED")]
    if successes:
        row.status = "COMPLETED"
        row.stage = "COMPLETED"
        row.progress = 100.0
        row.message = "Published" if any(status == "PUBLISHED" for status in statuses) else "Completed"
        row.finished_at = utcnow()
    else:
        _fail_row(
            row,
            row.error or "Publishing failed on every enabled platform.",
            row.error_code or "PUBLISH_FAILED",
            row.hint,
        )


def _advance_clip(db: Session, run: AutoProcessRun, row: AutoProcessClip, config: AutoProcessConfig) -> None:
    if row.status in TERMINAL_CLIP_STATES:
        return
    clip = db.get(Clip, row.clip_id)
    if clip is None:
        _fail_row(row, "The clip was deleted.", "CLIP_MISSING")
        return
    if run.cancel_requested or row.cancel_requested:
        _cancel_row(row)
        return

    try:
        if row.status == "PENDING":
            _start_render(db, run, row, clip, config)
        elif row.status == "RENDERING":
            _check_render(db, row, clip)
        elif row.status == "METADATA":
            _advance_metadata(db, row, clip, config)
        elif row.status == "VALIDATION":
            _advance_validation(db, row, clip, config)
        elif row.status == "WAITING_APPROVAL":
            if row.approved_at is not None:
                row.status = "PUBLISHING"
                row.stage = "PUBLISHING"
                row.progress = 75.0
                row.message = "Approved; publishing"
        elif row.status == "PUBLISHING":
            _advance_publishing(db, row, clip, config)
    except Exception as exc:  # one clip must never stop the rest
        logger.exception("Auto process clip %s failed", row.id)
        _fail_row(row, str(exc) or "Unexpected auto process error.", "AUTO_PROCESS_ERROR")


def _run_summary(run: AutoProcessRun) -> dict[str, Any]:
    rows = list(run.clips)
    return {
        "total": len(rows),
        "completed": sum(1 for row in rows if row.status == "COMPLETED"),
        "failed": sum(1 for row in rows if row.status == "FAILED"),
        "cancelled": sum(1 for row in rows if row.status == "CANCELLED"),
        "waiting_approval": sum(1 for row in rows if row.status == "WAITING_APPROVAL"),
        "youtube_published": sum(1 for row in rows if row.youtube_status == "PUBLISHED"),
        "instagram_published": sum(1 for row in rows if row.instagram_status == "PUBLISHED"),
        "saved": sum(1 for row in rows if row.youtube_status == "SAVED" or row.instagram_status == "SAVED"),
        "errors": [
            {"clip_id": row.clip_id, "message": row.error}
            for row in rows
            if row.status == "FAILED" and row.error
        ],
    }


def _finalize_run(run: AutoProcessRun) -> None:
    rows = list(run.clips)
    run.total_clips = len(rows)
    run.completed_clips = sum(1 for row in rows if row.status == "COMPLETED")
    run.failed_clips = sum(1 for row in rows if row.status == "FAILED")
    run.summary_json = _run_summary(run)
    if rows:
        run.progress = round(sum(float(row.progress or 0.0) for row in rows) / len(rows), 1)
    else:
        run.progress = 0.0

    active = [row for row in rows if row.status not in TERMINAL_CLIP_STATES]
    waiting = [row for row in rows if row.status == "WAITING_APPROVAL"]

    if run.cancel_requested:
        for row in active:
            _cancel_row(row)
        run.status = "CANCELLED"
        run.stage = "CANCELLED"
        run.message = "Auto process cancelled"
        run.finished_at = run.finished_at or utcnow()
        return

    if active:
        if waiting and all(
            row.status in TERMINAL_CLIP_STATES or row.status == "WAITING_APPROVAL" for row in rows
        ):
            run.status = "WAITING_APPROVAL"
            run.stage = "WAITING_APPROVAL"
            run.message = f"Waiting for approval on {len(waiting)} clip(s)"
        else:
            run.status = "PROCESSING"
            run.stage = "PROCESSING"
            run.message = f"Processing {len(active)} clip(s)"
        return

    if rows and run.failed_clips == len(rows):
        run.status = "FAILED"
        run.stage = "FAILED"
        run.error = "Every clip failed. Check the per-clip errors and retry."
        run.error_code = "AUTO_PROCESS_ALL_FAILED"
    else:
        run.status = "COMPLETED"
        run.stage = "COMPLETED"
        run.message = f"Finished {run.completed_clips}/{len(rows)} clip(s)"
        if run.failed_clips:
            run.message += f" — {run.failed_clips} failed"
    run.finished_at = run.finished_at or utcnow()


def _advance_run(run_id: str) -> None:
    with session_scope() as db:
        run = db.get(AutoProcessRun, run_id)
        if run is None or run.status in TERMINAL_RUN_STATES:
            return
        try:
            config = AutoProcessConfig.model_validate(run.config_json or {})
        except Exception as exc:
            run.status = "FAILED"
            run.stage = "FAILED"
            run.error = f"The stored auto process configuration is invalid: {exc}"[:2000]
            run.error_code = "AUTO_PROCESS_CONFIG_INVALID"
            run.finished_at = utcnow()
            return

        if run.status == "ANALYZING":
            job = db.get(Job, run.analysis_job_id) if run.analysis_job_id else None
            if job is None:
                if run.clips:
                    run.status = "PROCESSING"
                else:
                    run.status = "FAILED"
                    run.stage = "FAILED"
                    run.error = "The analysis job for this run no longer exists."
                    run.error_code = "ANALYSIS_JOB_MISSING"
                    run.finished_at = utcnow()
                    return
            elif job.status in ("FAILED", "CANCELLED"):
                run.status = "FAILED"
                run.stage = "FAILED"
                run.error = job.error or "Clip analysis failed."
                run.error_code = job.error_code or "ANALYSIS_FAILED"
                run.hint = job.hint
                run.finished_at = utcnow()
                return
            elif job.status == "COMPLETED":
                added = _snapshot_clips(db, run, config)
                if not added and not run.clips:
                    run.status = "FAILED"
                    run.stage = "FAILED"
                    run.error = "Analysis finished but produced no clips to process."
                    run.error_code = "NO_CLIPS_PRODUCED"
                    run.finished_at = utcnow()
                    return
                run.status = "PROCESSING"
                run.stage = "PROCESSING"
                run.message = f"Processing {len(run.clips)} clip(s)"
            else:
                run.progress = round(float(job.progress or 0.0) * 0.2, 1)
                run.message = job.message or "Analyzing source"
                return

        if run.status in ("QUEUED", "PROCESSING", "WAITING_APPROVAL"):
            if not run.clips:
                _snapshot_clips(db, run, config)
                if not run.clips:
                    run.status = "FAILED"
                    run.stage = "FAILED"
                    run.error = "No clips are available for this run."
                    run.error_code = "NO_CLIPS_SELECTED"
                    run.finished_at = utcnow()
                    return
                run.status = "PROCESSING"
                run.stage = "PROCESSING"

            for row in sorted(run.clips, key=lambda item: item.position):
                _advance_clip(db, run, row, config)
            _finalize_run(run)


# ---------------------------------------------------------------------------
# User actions
# ---------------------------------------------------------------------------


def get_run(db: Session, run_id: str) -> AutoProcessRun:
    run = db.get(AutoProcessRun, run_id)
    if run is None:
        raise NotFoundError("Auto process run not found.", code="AUTO_PROCESS_NOT_FOUND")
    return run


def get_clip_row(db: Session, row_id: str) -> AutoProcessClip:
    row = db.get(AutoProcessClip, row_id)
    if row is None:
        raise NotFoundError("Auto process clip not found.", code="AUTO_PROCESS_CLIP_NOT_FOUND")
    return row


def cancel_run(db: Session, run_id: str) -> AutoProcessRun:
    run = get_run(db, run_id)
    if run.status in TERMINAL_RUN_STATES:
        raise ConflictError("This auto process run is already finished.", code="AUTO_PROCESS_FINISHED")
    run.cancel_requested = True
    run.message = "Cancelling…"
    for row in run.clips:
        row.cancel_requested = True
        if row.status in ("RENDERING",):
            job = db.get(Job, row.render_job_id) if row.render_job_id else None
            if job is not None and job.status not in ("COMPLETED", "FAILED", "CANCELLED"):
                job.cancel_requested = True
                get_queue().cancel(job.id)
        elif row.status == "PUBLISHING":
            for platform in ("youtube", "instagram"):
                job_id = getattr(row, f"{platform}_job_id")
                if not job_id:
                    continue
                try:
                    publish_service.cancel_job(db, job_id)
                except AppError:
                    pass
        elif row.status in ("PENDING", "METADATA", "VALIDATION", "WAITING_APPROVAL"):
            _cancel_row(row, "Cancelled by the user")
    _finalize_run(run)
    db.commit()
    notify()
    return run


def _reset_channels(row: AutoProcessClip, config: AutoProcessConfig) -> None:
    row.youtube_status = "PENDING" if config.youtube.enabled else "DISABLED"
    row.instagram_status = "PENDING" if config.instagram.enabled else "DISABLED"
    row.youtube_job_id = None
    row.instagram_job_id = None


def retry_clip(db: Session, row_id: str) -> AutoProcessClip:
    row = get_clip_row(db, row_id)
    if row.status not in ("FAILED", "CANCELLED"):
        raise ConflictError(
            "Only a failed or cancelled auto process clip can be retried.",
            code="AUTO_PROCESS_NOT_RETRYABLE",
        )
    run = get_run(db, row.run_id)
    config = AutoProcessConfig.model_validate(run.config_json or {})
    clip = db.get(Clip, row.clip_id)

    row.cancel_requested = False
    row.error = None
    row.error_code = None
    row.hint = None
    row.finished_at = None
    _reset_channels(row, config)

    rendered = bool(
        clip is not None
        and clip.status == "COMPLETED"
        and clip.output_path
        and row.render_status == "COMPLETED"
    )
    metadata_ready = row.metadata_status == "COMPLETED"
    if rendered and metadata_ready:
        # The expensive stages already succeeded: retry only publishing.
        if config.publishing.mode == "save_only":
            row.status = "VALIDATION"
            row.stage = "VALIDATION"
            row.progress = 60.0
        else:
            row.status = "PUBLISHING"
            row.stage = "PUBLISHING"
            row.progress = 75.0
    elif rendered:
        # The render is still good; retry metadata generation instead of
        # re-encoding the same clip.
        row.status = "METADATA"
        row.stage = "METADATA"
        row.progress = 45.0
        row.metadata_status = "PENDING"
        if clip is not None:
            clip.metadata_status = "NONE"
            clip.metadata_error = None
    else:
        row.status = "PENDING"
        row.stage = "PENDING"
        row.progress = 0.0
        row.render_status = "PENDING"
        row.caption_status = "PENDING" if config.caption.enabled else "DISABLED"
        row.metadata_status = "PENDING"
        row.render_job_id = None

    row.message = "Retrying"
    run.status = "PROCESSING"
    run.stage = "PROCESSING"
    run.cancel_requested = False
    run.error = None
    run.error_code = None
    run.hint = None
    run.finished_at = None
    db.commit()
    notify()
    return row


def rerender_clip(db: Session, row_id: str) -> AutoProcessClip:
    row = get_clip_row(db, row_id)
    if row.status in ("RENDERING", "PUBLISHING") and not all(
        status in CHANNEL_TERMINAL for status in (row.youtube_status, row.instagram_status)
    ):
        raise ConflictError(
            "Wait for the current render or publish to finish before re-rendering.",
            code="AUTO_PROCESS_BUSY",
        )
    run = get_run(db, row.run_id)
    config = AutoProcessConfig.model_validate(run.config_json or {})
    clip = db.get(Clip, row.clip_id)
    if clip is None:
        raise NotFoundError("The clip for this auto process row no longer exists.", code="CLIP_NOT_FOUND")

    row.status = "PENDING"
    row.stage = "PENDING"
    row.progress = 0.0
    row.message = "Re-render queued"
    row.error = None
    row.error_code = None
    row.hint = None
    row.finished_at = None
    row.cancel_requested = False
    row.render_job_id = None
    row.render_status = "PENDING"
    row.caption_status = "PENDING" if config.caption.enabled else "DISABLED"
    row.render_settings_json = build_render_settings(clip, config)
    # A new render is a new file, so the previous approval no longer applies.
    row.approved_at = None
    _reset_channels(row, config)

    run.status = "PROCESSING"
    run.stage = "PROCESSING"
    run.cancel_requested = False
    run.error = None
    run.error_code = None
    run.hint = None
    run.finished_at = None
    db.commit()
    notify()
    return row


def update_metadata(db: Session, row_id: str, payload: AutoProcessMetadataUpdate) -> AutoProcessClip:
    row = get_clip_row(db, row_id)
    if payload.youtube is None and payload.instagram is None:
        raise ValidationError(
            "Provide YouTube or Instagram metadata to update.",
            code="NO_METADATA_PROVIDED",
        )
    if payload.youtube is not None:
        row.youtube_metadata_json = payload.youtube.model_dump(mode="json")
    if payload.instagram is not None:
        row.instagram_metadata_json = payload.instagram.model_dump(mode="json")
    row.message = "Metadata updated"
    db.commit()
    notify()
    return row


def approve_clip(db: Session, row_id: str) -> AutoProcessClip:
    row = get_clip_row(db, row_id)
    if row.status != "WAITING_APPROVAL":
        raise ConflictError(
            "This clip is not waiting for approval.",
            code="AUTO_PROCESS_NOT_WAITING_APPROVAL",
        )
    row.approved_at = utcnow()
    row.status = "PUBLISHING"
    row.stage = "PUBLISHING"
    row.progress = 75.0
    row.message = "Approved; publishing"
    run = get_run(db, row.run_id)
    run.status = "PROCESSING"
    run.stage = "PROCESSING"
    run.cancel_requested = False
    run.finished_at = None
    db.commit()
    notify()
    return row


def approve_all(db: Session, run_id: str) -> AutoProcessRun:
    run = get_run(db, run_id)
    approved = 0
    now = utcnow()
    for row in run.clips:
        if row.status != "WAITING_APPROVAL":
            continue
        row.approved_at = now
        row.status = "PUBLISHING"
        row.stage = "PUBLISHING"
        row.progress = 75.0
        row.message = "Approved; publishing"
        approved += 1
    if not approved:
        return run
    run.status = "PROCESSING"
    run.stage = "PROCESSING"
    run.cancel_requested = False
    run.finished_at = None
    db.commit()
    notify()
    return run


def publish_clip(db: Session, row_id: str, payload: PublishClipRequest) -> AutoProcessClip:
    row = get_clip_row(db, row_id)
    clip = db.get(Clip, row.clip_id)
    if clip is None:
        raise NotFoundError("The clip for this auto process row no longer exists.", code="CLIP_NOT_FOUND")
    if clip.status != "COMPLETED" or not clip.output_path:
        raise ConflictError(
            "Render the clip before publishing it.",
            hint="Use Re-render, then publish once the render completes.",
            code="CLIP_NOT_RENDERED",
        )
    if _publish_active(row):
        raise ConflictError("This clip is already publishing.", code="AUTO_PROCESS_BUSY")
    if row.status not in ("WAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED"):
        raise ConflictError(
            "Wait for this clip to finish its current stage before publishing it.",
            code="AUTO_PROCESS_BUSY",
        )

    run = get_run(db, row.run_id)
    config = AutoProcessConfig.model_validate(run.config_json or {})
    selected = set(payload.platforms)
    for platform in payload.platforms:
        if platform == "youtube" and not config.youtube.enabled:
            raise ValidationError(
                "YouTube Shorts is disabled for this run.",
                hint="Enable it in the auto process configuration, or start a new run.",
                code="PLATFORM_DISABLED",
            )
        if platform == "instagram" and not config.instagram.enabled:
            raise ValidationError(
                "Instagram Reels is disabled for this run.",
                hint="Enable it in the auto process configuration, or start a new run.",
                code="PLATFORM_DISABLED",
            )
        if platform == "youtube":
            row.youtube_status = "READY"
            row.youtube_job_id = None
        else:
            row.instagram_status = "READY"
            row.instagram_job_id = None

    # Platforms the user did not pick must not be uploaded on this pass. Leave
    # already terminal channels alone so a published video is never re-queued.
    for platform in ("youtube", "instagram"):
        if platform in selected:
            continue
        if getattr(row, f"{platform}_status") in ("READY", "PENDING"):
            setattr(row, f"{platform}_status", "SKIPPED")

    if payload.confirm_public or config.publishing.confirm_public:
        row.publish_confirmed = True

    row.approved_at = row.approved_at or utcnow()
    row.cancel_requested = False
    row.status = "PUBLISHING"
    row.stage = "PUBLISHING"
    row.progress = 75.0
    row.message = "Publishing"
    row.error = None
    row.error_code = None
    row.hint = None
    row.finished_at = None
    run.status = "PROCESSING"
    run.stage = "PROCESSING"
    run.cancel_requested = False
    run.finished_at = None
    db.commit()
    notify()
    return row


def list_runs(db: Session, project_id: str | None = None, limit: int = 20) -> list[AutoProcessRun]:
    query = select(AutoProcessRun).order_by(AutoProcessRun.created_at.desc()).limit(limit)
    if project_id:
        query = query.where(AutoProcessRun.project_id == project_id)
    return list(db.execute(query).scalars().all())


def latest_run(db: Session, project_id: str) -> AutoProcessRun | None:
    return db.execute(
        select(AutoProcessRun)
        .where(AutoProcessRun.project_id == project_id)
        .order_by(AutoProcessRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------


class AutoProcessScheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="auto-process-scheduler", daemon=True
            )
            self._thread.start()
        logger.info("Auto process scheduler started")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout=8)
        logger.info("Auto process scheduler stopped")

    def notify(self) -> None:
        self._wake.set()

    def _active_run_ids(self) -> list[str]:
        with session_scope() as db:
            rows = db.execute(
                select(AutoProcessRun.id)
                .where(AutoProcessRun.status.in_(ACTIVE_RUN_STATES))
                .order_by(AutoProcessRun.created_at.asc())
                .limit(20)
            ).scalars().all()
            return list(rows)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                for run_id in self._active_run_ids():
                    if self._stop.is_set():
                        break
                    try:
                        _advance_run(run_id)
                    except Exception:
                        logger.exception("Failed to advance auto process run %s", run_id)
            except Exception:
                logger.exception("Auto process scheduler tick failed")
            self._wake.wait(timeout=settings.auto_process_poll_sec)
            self._wake.clear()


_scheduler: AutoProcessScheduler | None = None
_scheduler_lock = threading.Lock()


def _scheduler_ref() -> AutoProcessScheduler:
    global _scheduler
    if _scheduler is None:
        with _scheduler_lock:
            if _scheduler is None:
                _scheduler = AutoProcessScheduler()
    return _scheduler


def start_auto_process() -> None:
    _scheduler_ref().start()


def stop_auto_process() -> None:
    if _scheduler is not None:
        _scheduler.stop()


def notify() -> None:
    _scheduler_ref().notify()
