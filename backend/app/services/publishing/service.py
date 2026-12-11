"""Durable background publishing jobs.

One row per clip + platform + render fingerprint makes publishing idempotent:
retrying a failed platform reuses the same row (and the provider's resumable
state), while a re-render produces a new fingerprint and therefore a new row.
The scheduler claims due rows atomically and runs them on a small thread pool so
YouTube and Instagram uploads do not block the render queue.
"""

from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppError, CancelledError, ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.db.models import Clip, Project, PublishJob, SocialAccount, utcnow
from app.db.session import session_scope
from app.schemas.publishing import (
    CompatibilityOut,
    InstagramMetadata,
    PublishDefaultsOut,
    PublishJobOut,
    PublishRequest,
    YouTubeMetadata,
)
from app.services.media_urls import clip_thumbnail_url, clip_video_url
from app.services.publishing import accounts, instagram, media, youtube
from app.services.publishing.errors import PublishingError, TokenExpiredError, redact
from app.services.publishing.mapping import default_instagram_metadata, default_youtube_metadata

logger = get_logger("services.publishing.service")

ACTIVE_STATES = ("QUEUED", "UPLOADING", "PROCESSING")
RETRYABLE_STATES = ("FAILED", "CANCELLED")
PLATFORMS = ("youtube", "instagram")


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _clip_ready(clip: Clip) -> None:
    if clip.status != "COMPLETED":
        raise ValidationError(
            "Render the clip before publishing it.",
            hint="Open the clip, render it, then press Publish.",
            code="CLIP_NOT_RENDERED",
        )
    media.resolve_output_path(clip)


def _public_needs_confirmation(request: PublishRequest) -> bool:
    return bool(
        "youtube" in request.platforms
        and request.youtube is not None
        and request.youtube.privacy_status == "public"
    )


def _validate_request(request: PublishRequest) -> None:
    if _public_needs_confirmation(request) and not request.confirm_public:
        raise ValidationError(
            "Publishing publicly requires explicit confirmation.",
            hint="Confirm the public visibility checkbox in the publish dialog.",
            code="PUBLIC_CONFIRM_REQUIRED",
        )
    if "instagram" in request.platforms and not settings.instagram_media_ready:
        raise ValidationError(
            "Instagram publishing needs a public HTTPS origin for the rendered video.",
            hint=(
                "Set PUBLIC_BASE_URL in backend/.env to a public HTTPS origin that reaches this "
                "backend (for example an ngrok or Cloudflare Tunnel URL), then restart."
            ),
            code="PUBLIC_BASE_URL_REQUIRED",
        )


def _compatibility_or_raise(clip: Clip, platform: str) -> media.MediaCompatibility:
    compatibility = media.check_platform(clip, platform)
    if not compatibility.ok:
        raise ValidationError(
            f"This clip cannot be published to {platform.title()} yet.",
            detail={"platform": platform, "errors": compatibility.errors},
            hint=" ".join(compatibility.errors),
            code="PLATFORM_INCOMPATIBLE",
        )
    return compatibility


def _metadata_payload(platform: str, request: PublishRequest) -> dict[str, Any]:
    if platform == "youtube":
        assert request.youtube is not None
        return request.youtube.model_dump()
    assert request.instagram is not None
    return request.instagram.model_dump()


def enqueue_publish(db: Session, clip: Clip, request: PublishRequest) -> list[PublishJob]:
    """Create or reuse one job per requested platform."""
    _clip_ready(clip)
    _validate_request(request)
    fingerprint = media.render_fingerprint(clip)

    jobs: list[PublishJob] = []
    for platform in request.platforms:
        account = accounts.require_account(db, platform)
        _compatibility_or_raise(clip, platform)
        key = f"{clip.id}:{platform}:{fingerprint}"
        job = db.execute(
            select(PublishJob).where(PublishJob.idempotency_key == key)
        ).scalar_one_or_none()

        payload = _metadata_payload(platform, request)
        if job is None:
            job = PublishJob(
                clip_id=clip.id,
                account_id=account.id,
                account_label=accounts.account_label(account),
                platform=platform,
                status="QUEUED",
                stage="QUEUED",
                progress=0.0,
                message="Queued",
                metadata_json=payload,
                max_attempts=settings.publishing_max_attempts,
                idempotency_key=key,
                render_fingerprint=fingerprint,
                resume_json={},
                history_json=[],
            )
            db.add(job)
        elif job.status == "PUBLISHED":
            # Never upload the same rendered file twice. The UI shows the
            # existing published URL instead.
            jobs.append(job)
            continue
        elif job.status in ACTIVE_STATES:
            job.account_id = account.id
            job.account_label = accounts.account_label(account)
            job.metadata_json = payload
            jobs.append(job)
            continue
        else:
            # Explicit re-publish after a failure: same row, provider resume
            # state preserved so a partially uploaded file is not duplicated.
            job.account_id = account.id
            job.account_label = accounts.account_label(account)
            job.metadata_json = payload
            job.status = "QUEUED"
            job.stage = "QUEUED"
            job.progress = 0.0
            job.message = "Queued"
            job.error = None
            job.error_code = None
            job.hint = None
            job.attempts = 0
            job.retry_count += 1
            job.cancel_requested = False
            job.next_attempt_at = None
            job.finished_at = None
            job.published_at = None
            job.remote_id = None
            job.remote_url = None
        jobs.append(job)

    db.commit()
    for job in jobs:
        db.refresh(job)
    notify()
    return jobs


def retry_job(db: Session, job_id: str) -> PublishJob:
    job = db.get(PublishJob, job_id)
    if job is None:
        raise NotFoundError("Publishing job not found.", code="PUBLISH_JOB_NOT_FOUND")
    if job.status not in RETRYABLE_STATES:
        raise ConflictError(
            "Only a failed or cancelled publish can be retried.",
            code="PUBLISH_NOT_RETRYABLE",
        )
    clip = db.get(Clip, job.clip_id)
    if clip is None:
        raise NotFoundError("The clip for this publish no longer exists.", code="CLIP_NOT_FOUND")
    _clip_ready(clip)
    if media.render_fingerprint(clip) != job.render_fingerprint:
        raise ConflictError(
            "The clip was re-rendered after this publish failed.",
            hint="Publish the new render instead. Retrying would upload the old file.",
            code="RENDER_CHANGED",
        )
    account = db.get(SocialAccount, job.account_id) if job.account_id else None
    if account is None:
        raise ValidationError(
            f"Reconnect the {job.platform.title()} account before retrying.",
            code="ACCOUNT_NOT_CONNECTED",
        )
    job.account_label = accounts.account_label(account)
    job.status = "QUEUED"
    job.stage = "QUEUED"
    job.progress = 0.0
    job.message = "Queued for retry"
    job.error = None
    job.error_code = None
    job.hint = None
    job.attempts = 0
    job.retry_count += 1
    job.cancel_requested = False
    job.next_attempt_at = None
    job.finished_at = None
    db.commit()
    db.refresh(job)
    notify()
    return job


def cancel_job(db: Session, job_id: str) -> PublishJob:
    job = db.get(PublishJob, job_id)
    if job is None:
        raise NotFoundError("Publishing job not found.", code="PUBLISH_JOB_NOT_FOUND")
    if job.status not in ACTIVE_STATES:
        raise ConflictError("This publish is already finished.", code="PUBLISH_ALREADY_FINISHED")
    job.cancel_requested = True
    if job.status == "QUEUED":
        job.status = "CANCELLED"
        job.stage = "CANCELLED"
        job.message = "Cancelled"
        job.finished_at = utcnow()
    else:
        job.message = "Cancelling…"
    db.commit()
    db.refresh(job)
    _scheduler_ref().cancel(job.id)
    return job


def _editing_preset(db: Session, clip_id: str) -> str | None:
    from app.db.models import AutoProcessClip, AutoProcessRun

    row = db.execute(
        select(AutoProcessClip)
        .where(AutoProcessClip.clip_id == clip_id)
        .order_by(AutoProcessClip.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None
    run = db.get(AutoProcessRun, row.run_id)
    data = (run.config_json or {}) if run is not None else {}
    value = data.get("editing_preset")
    return str(value) if value else None


def _display_title(metadata: dict[str, Any], clip: Clip | None) -> str | None:
    """Best label for publishing history across both platforms."""

    for key in ("display_title", "title"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:100]
    caption = metadata.get("caption")
    if isinstance(caption, str):
        for line in caption.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return " ".join(line.split())[:100]
    return (clip.title if clip is not None else None) or None


def serialize_job(db: Session, job: PublishJob) -> PublishJobOut:
    clip = db.get(Clip, job.clip_id)
    project = db.get(Project, clip.project_id) if clip is not None else None
    account = db.get(SocialAccount, job.account_id) if job.account_id else None
    clip_title = clip.title if clip is not None else "Deleted clip"
    metadata = dict(job.metadata_json or {})
    return PublishJobOut(
        id=job.id,
        clip_id=job.clip_id,
        project_id=clip.project_id if clip is not None else None,
        project_title=project.title if project is not None else None,
        clip_title=clip_title,
        clip_thumbnail_url=clip_thumbnail_url(clip) if clip is not None and clip.thumbnail_path else None,
        clip_video_url=clip_video_url(clip) if clip is not None and clip.output_path else None,
        platform=job.platform,  # type: ignore[arg-type]
        status=job.status,  # type: ignore[arg-type]
        stage=job.stage,
        progress=job.progress,
        message=job.message,
        account_id=job.account_id,
        account_username=account.username if account is not None else None,
        account_display_name=account.display_name if account is not None else None,
        account_avatar_url=account.avatar_url if account is not None else None,
        account_label=job.account_label,
        metadata=metadata,
        display_title=_display_title(metadata, clip),
        editing_preset=_editing_preset(db, job.clip_id),
        remote_id=job.remote_id,
        remote_url=job.remote_url,
        error=job.error,
        error_code=job.error_code,
        hint=job.hint,
        attempts=job.attempts,
        retry_count=job.retry_count,
        max_attempts=job.max_attempts,
        cancel_requested=job.cancel_requested,
        can_retry=job.status in RETRYABLE_STATES,
        can_cancel=job.status in ACTIVE_STATES and not job.cancel_requested,
        next_attempt_at=_aware(job.next_attempt_at),
        created_at=_aware(job.created_at) or utcnow(),
        started_at=_aware(job.started_at),
        finished_at=_aware(job.finished_at),
        published_at=_aware(job.published_at),
    )


def _compatibility_out(compatibility: media.MediaCompatibility) -> CompatibilityOut:
    info = compatibility.info
    return CompatibilityOut(
        platform=compatibility.platform,  # type: ignore[arg-type]
        ok=compatibility.ok,
        errors=compatibility.errors,
        warnings=compatibility.warnings,
        width=info.width if info else None,
        height=info.height if info else None,
        duration=info.duration if info else None,
        fps=info.fps if info else None,
        video_codec=info.video_codec if info else None,
        audio_codec=info.audio_codec if info else None,
        size_bytes=info.size_bytes if info else None,
        aspect_ratio=info.aspect_ratio if info else None,
    )


def build_defaults(db: Session, clip: Clip) -> PublishDefaultsOut:
    project = db.get(Project, clip.project_id)
    fingerprint = media.render_fingerprint(clip)
    rendered = clip.status == "COMPLETED" and bool(clip.output_path)
    warnings: list[str] = []
    if not rendered:
        warnings.append("Render this clip before publishing.")
    if clip.metadata_status != "COMPLETED":
        warnings.append(
            "Upload metadata has not been generated yet. The fields below use the clip's own "
            "title and description; edit them before publishing."
        )
    if not settings.instagram_media_ready:
        warnings.append(
            "Instagram needs PUBLIC_BASE_URL set to a public HTTPS origin before it can publish."
        )

    existing = db.execute(
        select(PublishJob)
        .where(PublishJob.clip_id == clip.id, PublishJob.render_fingerprint == fingerprint)
        .order_by(PublishJob.created_at.desc())
    ).scalars().all()

    from app.schemas.publishing import YOUTUBE_CATEGORIES

    return PublishDefaultsOut(
        clip_id=clip.id,
        project_id=clip.project_id,
        project_title=project.title if project is not None else "",
        clip_title=clip.title,
        clip_duration=clip.duration or 0.0,
        thumbnail_url=clip_thumbnail_url(clip) if clip.thumbnail_path else None,
        custom_thumbnail_url=(
            f"/api/clips/{clip.id}/publish/thumbnail?v={int(custom.stat().st_mtime)}"
            if (custom := media.custom_thumbnail_path(clip.id)) is not None
            else None
        ),
        video_url=clip_video_url(clip) if clip.output_path else None,
        rendered=rendered,
        render_fingerprint=fingerprint,
        width=clip.out_width,
        height=clip.out_height,
        size_bytes=clip.file_size,
        accounts=[
            accounts.account_to_out(accounts.get_account(db, "youtube"), "youtube"),
            accounts.account_to_out(accounts.get_account(db, "instagram"), "instagram"),
        ],
        youtube=default_youtube_metadata(clip),
        instagram=default_instagram_metadata(clip),
        youtube_compatibility=_compatibility_out(media.check_platform(clip, "youtube")),
        instagram_compatibility=_compatibility_out(media.check_platform(clip, "instagram")),
        youtube_categories=YOUTUBE_CATEGORIES,
        public_base_url_configured=bool(settings.public_base_url),
        instagram_media_ready=settings.instagram_media_ready,
        existing_jobs=[serialize_job(db, job) for job in existing],
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def _update_job(job_id: str, **values: Any) -> None:
    with session_scope() as db:
        job = db.get(PublishJob, job_id)
        if job is None:
            return
        for key, value in values.items():
            setattr(job, key, value)


def _save_resume(job_id: str, resume: dict[str, Any]) -> None:
    _update_job(job_id, resume_json=dict(resume))


def _retry_delay(attempt: int, retry_after: float | None = None) -> float:
    """Equal-jitter exponential backoff for a durable job retry."""
    base = float(settings.publishing_retry_base_sec)
    cap = float(settings.publishing_retry_max_sec)
    exponential = min(cap, base * (2 ** max(0, attempt - 1)))
    delay = random.uniform(exponential * 0.5, exponential)
    if retry_after is not None:
        # Never ignore a provider's Retry-After, even if it exceeds our cap.
        delay = max(delay, retry_after)
    return delay


def _load_job_snapshot(job_id: str) -> dict[str, Any] | None:
    with session_scope() as db:
        job = db.get(PublishJob, job_id)
        if job is None:
            return None
        clip = db.get(Clip, job.clip_id)
        if clip is None:
            return None
        return {
            "status": job.status,
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
            "platform": job.platform,
            "clip_id": clip.id,
            "clip_title": clip.title,
            "output_path": clip.output_path,
            "thumbnail_path": clip.thumbnail_path,
            "render_fingerprint": job.render_fingerprint,
            "metadata": dict(job.metadata_json or {}),
            "resume": dict(job.resume_json or {}),
            "cancel_requested": bool(job.cancel_requested),
        }


def _resolve_credentials(job_id: str, *, force_refresh: bool) -> tuple[str, str]:
    with session_scope() as db:
        job = db.get(PublishJob, job_id)
        if job is None:
            raise NotFoundError("Publishing job not found.", code="PUBLISH_JOB_NOT_FOUND")
        account = db.get(SocialAccount, job.account_id) if job.account_id else None
        if account is None:
            raise ValidationError(
                f"Reconnect the {job.platform.title()} account before publishing.",
                hint="Open Settings → Connected accounts.",
                code="ACCOUNT_NOT_CONNECTED",
            )
        token = accounts.access_token_for(db, account, force_refresh=force_refresh)
        return token, account.platform_user_id


def _finish_success(job_id: str, remote_id: str, remote_url: str) -> None:
    now = utcnow()
    _update_job(
        job_id,
        status="PUBLISHED",
        stage="DONE",
        progress=1.0,
        message="Published",
        remote_id=remote_id,
        remote_url=remote_url or None,
        error=None,
        error_code=None,
        hint=None,
        resume_json={},
        finished_at=now,
        published_at=now,
        next_attempt_at=None,
    )


def _finish_failure(job_id: str, exc: Exception) -> None:
    now = utcnow()
    with session_scope() as db:
        job = db.get(PublishJob, job_id)
        if job is None:
            return
        if isinstance(exc, CancelledError) or job.cancel_requested:
            job.status = "CANCELLED"
            job.stage = "CANCELLED"
            job.message = "Cancelled"
            job.finished_at = now
            job.next_attempt_at = None
            return

        if isinstance(exc, PublishingError):
            message = exc.message
            code = exc.code
            hint = exc.hint
            retryable = exc.retryable
            uncertain = exc.uncertain
        elif isinstance(exc, AppError):
            message = exc.message
            code = exc.code
            hint = exc.hint
            # Local validation/conflict errors will not fix themselves.
            retryable = False
            uncertain = False
        else:
            message = "Publishing failed unexpectedly."
            code = "PUBLISHING_FAILED"
            hint = "Check the backend logs for details."
            retryable = True
            uncertain = False

        job.attempts += 1
        job.error = redact(message, 2000)
        job.error_code = code
        job.hint = hint

        http_status = getattr(exc, "http_status", None)
        category = getattr(exc, "category", None)
        retry_after = getattr(exc, "retry_after", None)
        resuming = bool((job.resume_json or {}).get("session_uri"))

        if retryable and job.attempts < job.max_attempts and not job.cancel_requested:
            delay = _retry_delay(job.attempts, retry_after)
            job.status = "QUEUED"
            job.stage = "RETRY_WAIT"
            job.next_attempt_at = now + timedelta(seconds=delay)
            action = "Resuming upload" if resuming else "Retrying"
            job.message = (
                f"{action} in {int(round(delay))}s "
                f"(attempt {job.attempts + 1} of {job.max_attempts})"
            )
        else:
            job.status = "FAILED"
            job.stage = "FAILED"
            job.finished_at = now
            job.next_attempt_at = None
            job.message = "Failed — action required" if not retryable else "Failed"
            if uncertain:
                prefix = "The platform may have accepted this post. Check it before retrying. "
                job.hint = prefix + (hint or "")

        logger.warning(
            "Publish job %s attempt %s/%s failed: %s (code=%s status=%s category=%s "
            "retry_after=%s resumed=%s next=%s)",
            job_id,
            job.attempts,
            job.max_attempts,
            message,
            code,
            http_status,
            category,
            retry_after,
            resuming,
            job.next_attempt_at.isoformat() if job.next_attempt_at else None,
        )


def _execute(job_id: str, cancel_event: threading.Event) -> None:
    snapshot = _load_job_snapshot(job_id)
    if snapshot is None:
        return
    # Defensive idempotency: never upload a job that already finished, even if
    # a stale worker was handed the same id twice.
    if snapshot["status"] in ("PUBLISHED", "CANCELLED", "FAILED"):
        logger.info(
            "Skipping publish job %s because it is already %s", job_id, snapshot["status"]
        )
        return
    if snapshot["cancel_requested"]:
        _finish_failure(job_id, CancelledError("Publishing was cancelled.", code="PUBLISH_CANCELLED"))
        return

    with session_scope() as db:
        clip = db.get(Clip, snapshot["clip_id"])
        if clip is None:
            _finish_failure(job_id, ValidationError("The clip no longer exists.", code="CLIP_NOT_FOUND"))
            return
        try:
            _clip_ready(clip)
        except AppError as exc:
            _finish_failure(job_id, exc)
            return
        if media.render_fingerprint(clip) != snapshot["render_fingerprint"]:
            _finish_failure(
                job_id,
                ConflictError(
                    "The clip was re-rendered after this publish was queued.",
                    hint="Publish the new render instead.",
                    code="RENDER_CHANGED",
                ),
            )
            return
        path = media.resolve_output_path(clip)
        thumbnail_path = Path(snapshot["thumbnail_path"]) if snapshot["thumbnail_path"] else None
        clip_id = clip.id

    platform = snapshot["platform"]
    state = {"last": -1.0, "last_at": 0.0}

    def on_progress(value: float, message: str) -> None:
        now = time.monotonic()
        if value < 1.0 and (value - state["last"]) < 0.01 and (now - state["last_at"]) < 1.0:
            return
        state["last"] = value
        state["last_at"] = now
        values: dict[str, Any] = {
            "progress": max(0.0, min(1.0, value)),
            "message": message[:500],
        }
        if platform == "instagram":
            # Instagram has no resumable byte stream; the container poll is the
            # processing phase.
            if value >= 0.4:
                values.update(stage="PROCESSING", status="PROCESSING")
            else:
                values.update(stage="UPLOADING", status="UPLOADING")
        else:
            # The stage is owned by on_stage so RESUMING/RETRY_WAIT survive a
            # progress tick.
            values["status"] = "UPLOADING"
        _update_job(job_id, **values)

    def on_stage(stage: str, message: str) -> None:
        if stage == "DONE":
            return
        _update_job(job_id, stage=stage, message=message[:500])

    def on_resume(resume: dict[str, Any]) -> None:
        _save_resume(job_id, resume)

    last_error: Exception | None = None
    for token_attempt in range(2):
        try:
            # The provider may have persisted resumable state during the first
            # attempt (for example before a 401), so reload it every time.
            with session_scope() as db:
                row = db.get(PublishJob, job_id)
                if row is not None:
                    snapshot["resume"] = dict(row.resume_json or {})
            token, user_id = _resolve_credentials(job_id, force_refresh=token_attempt > 0)
            resumable = bool((snapshot["resume"] or {}).get("session_uri"))
            logger.info(
                "Publish job %s attempt %s/%s starting platform=%s token_refresh=%s resumable=%s",
                job_id,
                snapshot["attempts"] + 1,
                snapshot["max_attempts"],
                platform,
                token_attempt > 0,
                resumable,
            )
            if platform == "youtube":
                metadata = YouTubeMetadata.model_validate(snapshot["metadata"])
                selected_thumbnail = thumbnail_path
                if not metadata.use_custom_thumbnail:
                    selected_thumbnail = None
                else:
                    custom = media.custom_thumbnail_path(clip_id)
                    if custom is not None:
                        selected_thumbnail = custom
                publisher = youtube.YouTubePublisher(
                    token,
                    on_progress=on_progress,
                    on_resume=on_resume,
                    on_stage=on_stage,
                    cancel_event=cancel_event,
                )
                result = publisher.upload(
                    path,
                    metadata,
                    resume=snapshot["resume"],
                    thumbnail_path=selected_thumbnail,
                )
            else:
                metadata = InstagramMetadata.model_validate(snapshot["metadata"])
                media_url = media.signed_media_url(clip_id, job_id)
                publisher = instagram.InstagramPublisher(
                    token,
                    user_id,
                    on_progress=on_progress,
                    on_resume=on_resume,
                    cancel_event=cancel_event,
                )
                result = publisher.publish(media_url, metadata, resume=snapshot["resume"])
            _finish_success(job_id, result.video_id if platform == "youtube" else result.media_id, result.url)
            return
        except TokenExpiredError as exc:
            last_error = exc
            if token_attempt == 0:
                logger.info("Refreshing %s token for publish job %s", platform, job_id)
                continue
            break
        except (PublishingError, AppError, PydanticValidationError) as exc:
            _finish_failure(job_id, exc)
            return
        except Exception as exc:  # noqa: BLE001 - a worker must never die silently
            logger.exception("Unhandled publishing error for job %s", job_id)
            _finish_failure(job_id, exc)
            return

    if last_error is not None:
        _finish_failure(job_id, last_error)


class PublishScheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        self._inflight: set[str] = set()
        self._cancel_events: dict[str, threading.Event] = {}

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._recover()
        self._stop.clear()
        self._executor = ThreadPoolExecutor(
            max_workers=settings.publishing_max_workers, thread_name_prefix="clipforge-publish"
        )
        self._thread = threading.Thread(target=self._loop, name="clipforge-publish-scheduler", daemon=True)
        self._thread.start()
        logger.info("Publishing scheduler started")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            events = list(self._cancel_events.values())
        for event in events:
            event.set()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        logger.info("Publishing scheduler stopped")

    def notify(self) -> None:
        self._wake.set()

    def cancel(self, job_id: str) -> None:
        with self._lock:
            event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()

    # -- recovery --------------------------------------------------------

    def _recover(self) -> None:
        with session_scope() as db:
            rows = db.execute(
                select(PublishJob).where(PublishJob.status.in_(("UPLOADING", "PROCESSING")))
            ).scalars().all()
            for job in rows:
                if job.cancel_requested:
                    job.status = "CANCELLED"
                    job.stage = "CANCELLED"
                    job.message = "Cancelled"
                    job.finished_at = utcnow()
                else:
                    job.status = "QUEUED"
                    job.stage = "QUEUED"
                    job.message = "Re-queued after restart"
                    job.next_attempt_at = None
                logger.warning("Recovered publish job %s -> %s", job.id, job.status)

    # -- claim / run -----------------------------------------------------

    def _claim(self) -> str | None:
        with session_scope() as db:
            now = utcnow()
            job = db.execute(
                select(PublishJob)
                .where(
                    PublishJob.status == "QUEUED",
                    or_(PublishJob.next_attempt_at.is_(None), PublishJob.next_attempt_at <= now),
                )
                .order_by(PublishJob.created_at.asc())
                .limit(1)
            ).scalar_one_or_none()
            if job is None:
                return None
            result = db.execute(
                update(PublishJob)
                .where(PublishJob.id == job.id, PublishJob.status == "QUEUED")
                .values(
                    status="UPLOADING",
                    stage="STARTING",
                    message="Starting upload",
                    started_at=job.started_at or now,
                    last_attempt_at=now,
                    next_attempt_at=None,
                )
            )
            if result.rowcount != 1:
                return None
            return job.id

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                has_capacity = len(self._inflight) < settings.publishing_max_workers
            if not has_capacity:
                self._wake.wait(timeout=0.5)
                self._wake.clear()
                continue

            job_id = None
            try:
                job_id = self._claim()
            except Exception:
                logger.exception("Failed to claim a publishing job")
                time.sleep(2)

            if not job_id:
                self._wake.wait(timeout=settings.publishing_poll_sec)
                self._wake.clear()
                continue

            cancel_event = threading.Event()
            with self._lock:
                self._inflight.add(job_id)
                self._cancel_events[job_id] = cancel_event
            logger.info("Publishing worker picked up job %s", job_id)
            executor = self._executor
            if executor is None:
                with self._lock:
                    self._inflight.discard(job_id)
                    self._cancel_events.pop(job_id, None)
                break
            executor.submit(self._run, job_id, cancel_event)

    def _run(self, job_id: str, cancel_event: threading.Event) -> None:
        try:
            _execute(job_id, cancel_event)
        except Exception:
            logger.exception("Unhandled publish worker error for job %s", job_id)
            try:
                _finish_failure(job_id, RuntimeError("Publishing worker crashed."))
            except Exception:  # pragma: no cover - last resort
                logger.exception("Could not record publish failure for %s", job_id)
        finally:
            with self._lock:
                self._inflight.discard(job_id)
                self._cancel_events.pop(job_id, None)
            self._wake.set()


_scheduler: PublishScheduler | None = None


def _scheduler_ref() -> PublishScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = PublishScheduler()
    return _scheduler


def start_publishing() -> None:
    _scheduler_ref().start()


def stop_publishing() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.stop()
        _scheduler = None


def notify() -> None:
    _scheduler_ref().notify()
