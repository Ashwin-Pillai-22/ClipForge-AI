"""Global Auto Edit & Upload defaults and automatic enqueue helpers.

This module deliberately contains no renderer, transcriber or uploader. It only
persists preferences and turns generated clips into durable
:class:`AutoProcessRun` rows, which are advanced by the existing scheduler and
existing single-lane worker.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    AutoEditSettingsRow,
    AutoProcessClip,
    AutoProcessRun,
    Clip,
    Project,
    PublishJob,
    SocialAccount,
    utcnow,
)
from app.schemas.auto_edit import AutoEditSettings, AutoEditSettingsOut, AutoEditSettingsUpdate
from app.schemas.auto_process import AutoProcessConfig

logger = get_logger("services.auto_edit")

SETTINGS_ID = "global"

EDITING_STATUSES = (
    "Waiting for editing",
    "Transcribing",
    "Editing",
    "Rendering",
    "Ready to upload",
    "Uploading",
    "Published",
    "Failed",
)


# ---------------------------------------------------------------------------
# Persistent defaults
# ---------------------------------------------------------------------------


def get_settings(db: Session) -> AutoEditSettings:
    row = db.get(AutoEditSettingsRow, SETTINGS_ID)
    raw = dict(row.settings_json or {}) if row is not None else {}
    try:
        return AutoEditSettings.model_validate(raw)
    except Exception:
        # A malformed row must never take down settings, analysis or live
        # clipping. Fall back to the documented safe defaults.
        return AutoEditSettings()


def save_settings(db: Session, update: AutoEditSettingsUpdate) -> AutoEditSettingsOut:
    current = get_settings(db).model_dump()
    incoming = update.model_dump(exclude_none=True)
    for key, value in incoming.items():
        if key == "config" and isinstance(value, dict):
            current["config"] = {**current["config"], **value}
        else:
            current[key] = value
    validated = AutoEditSettings.model_validate(current)
    row = db.get(AutoEditSettingsRow, SETTINGS_ID)
    if row is None:
        row = AutoEditSettingsRow(id=SETTINGS_ID)
        db.add(row)
    row.settings_json = validated.model_dump(mode="json")
    row.updated_at = utcnow()
    db.commit()
    db.refresh(row)
    return serialize_settings(db, validated, row.updated_at)


def serialize_settings(
    db: Session, settings: AutoEditSettings, updated_at: Any = None
) -> AutoEditSettingsOut:
    if updated_at is None:
        row = db.get(AutoEditSettingsRow, SETTINGS_ID)
        updated_at = row.updated_at if row is not None else None
    # Connection state is reported without exposing tokens. A disconnected or
    # expired account is not treated as ready for automatic uploads.
    connected = db.execute(
        select(SocialAccount.id).where(
            SocialAccount.platform == "youtube",
            SocialAccount.status.in_(("CONNECTED", "READY")),
            SocialAccount.access_token_enc.is_not(None),
            SocialAccount.access_token_enc != "",
        ).limit(1)
    ).scalar_one_or_none()
    return AutoEditSettingsOut(
        **settings.model_dump(),
        youtube_connected=connected is not None,
        updated_at=updated_at,
    )


def resolve_config(settings: AutoEditSettings, *, auto_enqueue: bool) -> AutoProcessConfig:
    """Build the config stored on an automatic run.

    Presets and output settings always come from saved defaults. Automatic runs
    additionally derive upload enablement from those defaults, while every path
    (including manual auto-edit) enforces the global public-upload gate.
    """

    from app.services.auto_process import apply_editing_preset

    config = apply_editing_preset(settings.config, settings.preset)
    config.render.aspect_ratio = settings.output_format
    config.youtube.destination = settings.upload_destination
    config.editing_preset = settings.preset

    # The global opt-in is required for every automatic path, including a
    # manual "Auto edit this clip" request. A legacy config that happens to
    # have confirm_public=true must never bypass this gate.
    config.publishing.confirm_public = bool(
        settings.allow_public_uploads and config.youtube.visibility == "public"
    )

    if auto_enqueue:
        # Global upload opt-in is the only thing that enables uploads for a
        # clip created without an explicit per-clip request.
        config.youtube.enabled = settings.auto_upload_enabled
        config.instagram.enabled = False
        config.publishing.mode = "publish" if settings.auto_upload_enabled else "save_only"
    return config


# ---------------------------------------------------------------------------
# Automatic enqueue
# ---------------------------------------------------------------------------


def enqueue_auto_edit(
    db: Session,
    project: Project,
    clip_ids: list[str],
    *,
    trigger: str = "auto",
) -> AutoProcessRun | None:
    """Create or extend a durable run for generated clips.

    The call is fast and DB-only so it is safe from the analysis worker and the
    live-clip worker. Duplicate calls are idempotent: an existing row for a
    clip is never recreated, and an existing active run is extended.
    """

    from app.services import auto_process

    settings = get_settings(db)
    if trigger != "manual" and not settings.auto_edit_enabled:
        return None
    if not clip_ids:
        return None

    clips = list(
        db.execute(
            select(Clip).where(Clip.id.in_(clip_ids), Clip.project_id == project.id)
        ).scalars().all()
    )
    if not clips:
        return None

    config = resolve_config(settings, auto_enqueue=(trigger != "manual"))
    active = db.execute(
        select(AutoProcessRun)
        .where(
            AutoProcessRun.project_id == project.id,
            AutoProcessRun.status.in_(auto_process.ACTIVE_RUN_STATES),
        )
        .order_by(AutoProcessRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    if active is not None:
        run_config = AutoProcessConfig.model_validate(active.config_json or {})
        known = {row.clip_id for row in active.clips}
        added = 0
        for clip in clips:
            if clip.id in known:
                continue
            db.add(
                AutoProcessClip(
                    run_id=active.id,
                    clip_id=clip.id,
                    position=len(active.clips) + added,
                    status="PENDING",
                    stage="PENDING",
                    message="Queued by automatic editing",
                    caption_status="PENDING" if run_config.caption.enabled else "DISABLED",
                    render_status="PENDING",
                    metadata_status="PENDING",
                    youtube_status="PENDING" if run_config.youtube.enabled else "DISABLED",
                    instagram_status="DISABLED",
                    render_settings_json=auto_process.build_render_settings(clip, run_config),
                )
            )
            added += 1
        if added:
            active.total_clips = len(active.clips) + added
            if active.status == "COMPLETED":
                active.status = "PROCESSING"
            db.commit()
            auto_process.notify()
            logger.info("Added %d clip(s) to active auto edit run %s", added, active.id)
        return active

    run = auto_process.create_run(db, project, config)
    logger.info(
        "Queued automatic editing for %d clip(s) (trigger=%s, preset=%s, upload=%s)",
        len(clips),
        trigger,
        settings.preset,
        settings.auto_upload_enabled,
    )
    return run


def enqueue_from_worker(db: Session, project_id: str, clip_ids: list[str], trigger: str) -> None:
    """Worker-safe wrapper: never let scheduling break the producer job."""

    try:
        project = db.get(Project, project_id)
        if project is None or not clip_ids:
            return
        enqueue_auto_edit(db, project, clip_ids, trigger=trigger)
    except Exception as exc:  # pragma: no cover - defensive worker boundary
        logger.warning("Automatic edit enqueue skipped (%s): %s", trigger, exc)


# ---------------------------------------------------------------------------
# Derived per-clip status
# ---------------------------------------------------------------------------


def _status_for_row(row: AutoProcessClip, job: PublishJob | None) -> str:
    if row.youtube_status == "PUBLISHED" or (job is not None and job.status == "PUBLISHED"):
        return "Published"
    if row.status == "FAILED" or (job is not None and job.status == "FAILED"):
        return "Failed"
    if row.youtube_status in ("RUNNING", "PROCESSING", "UPLOADING") or (
        job is not None and job.status in ("UPLOADING", "PROCESSING", "QUEUED")
    ):
        return "Uploading"
    if row.status == "WAITING_APPROVAL" or row.youtube_status in ("SAVED", "READY"):
        return "Ready to upload"
    if row.status == "RENDERING" or row.render_status == "RUNNING":
        return "Rendering"
    stage = (row.stage or "").upper()
    if "TRANSCRIB" in stage:
        return "Transcribing"
    return "Editing"


def clip_edit_status(db: Session, clip_id: str) -> dict[str, Any]:
    """Return display fields without changing durable pipeline tables."""

    row = db.execute(
        select(AutoProcessClip)
        .where(AutoProcessClip.clip_id == clip_id)
        .order_by(AutoProcessClip.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return {
            "editing_status": "Waiting for editing",
            "editing_preset": None,
            "publish_url": None,
            "publish_error": None,
        }
    job = db.execute(
        select(PublishJob)
        .where(
            PublishJob.clip_id == clip_id,
            PublishJob.platform == "youtube",
        )
        .order_by(PublishJob.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    run = db.get(AutoProcessRun, row.run_id)
    config = (run.config_json or {}) if run is not None else {}
    return {
        "editing_status": _status_for_row(row, job),
        "editing_preset": config.get("editing_preset"),
        "publish_url": job.remote_url if job is not None else None,
        "publish_error": job.error or row.error if job is not None else row.error,
    }
