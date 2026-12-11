"""ORM models.

Relational columns hold lifecycle state; JSON columns hold stage artifacts
(scores, transcript payloads, render settings) that are consumed as a unit.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Float, ForeignKey, Index, Integer, String, Text, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db.session import Base


def _uuid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("prj"))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), default="upload")  # upload | url
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="DRAFT", index=True)

    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    video_codec: Mapped[str | None] = mapped_column(String(60), nullable=True)
    audio_codec: Mapped[str | None] = mapped_column(String(60), nullable=True)
    audio_channels: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sample_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_audio: Mapped[bool] = mapped_column(default=False)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Cached facecam detection + the user's layout selection. Kept out of
    # settings_json because that column is replaced wholesale by ProjectUpdate.
    facecam_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    jobs: Mapped[list["Job"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    clips: Mapped[list["Clip"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    transcript: Mapped["Transcript | None"] = relationship(
        back_populates="project", cascade="all, delete-orphan", uselist=False
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("job"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30), default="analyze")  # analyze | render
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="QUEUED")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(String(500), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    logs_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[Project] = relationship(back_populates="jobs")


class Transcript(Base):
    __tablename__ = "transcripts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("trn"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True, index=True
    )
    language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    language_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    segments_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    words_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    project: Mapped[Project] = relationship(back_populates="transcript")


class Clip(Base):
    __tablename__ = "clips"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("clip"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)

    start: Mapped[float] = mapped_column(Float, nullable=False)
    end: Mapped[float] = mapped_column(Float, nullable=False)
    duration: Mapped[float] = mapped_column(Float, nullable=False)

    title: Mapped[str] = mapped_column(String(300), default="Untitled clip")
    hook: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(60), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    opening_line: Mapped[str | None] = mapped_column(Text, nullable=True)
    closing_line: Mapped[str | None] = mapped_column(Text, nullable=True)

    scores_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    composite_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    potential: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    warnings_json: Mapped[list[str]] = mapped_column(JSON, default=list)

    status: Mapped[str] = mapped_column(String(20), default="SUGGESTED", index=True)
    render_settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mood_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    # Upload metadata is generated in parallel with rendering and edited by the
    # user afterwards. The JSON column holds the validated UploadMetadata
    # payload; the scalar columns hold lifecycle state so the UI can poll it
    # without parsing the payload.
    upload_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    metadata_status: Mapped[str] = mapped_column(String(20), default="NONE", index=True)
    metadata_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_platform: Mapped[str] = mapped_column(String(20), default="youtube_shorts")
    metadata_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    output_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    out_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    out_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    render_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    render_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    render_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    rendered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    project: Mapped[Project] = relationship(back_populates="clips")
    publish_jobs: Mapped[list["PublishJob"]] = relationship(
        back_populates="clip", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_clips_project_score", "project_id", "composite_score"),
        Index("ix_clips_project_status", "project_id", "status"),
    )


class SocialAccount(Base):
    """One connected platform account.

    The app is local and single-user, so one account per platform keeps the
    publish dialog unambiguous. Reconnecting replaces the stored credentials in
    place. Tokens are always encrypted before they reach these columns.
    """

    __tablename__ = "social_accounts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("soc"))
    platform: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    platform_user_id: Mapped[str] = mapped_column(String(120), default="")
    username: Mapped[str] = mapped_column(String(160), default="")
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    access_token_enc: Mapped[str] = mapped_column(Text, default="")
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_type: Mapped[str] = mapped_column(String(40), default="Bearer")
    scopes: Mapped[str] = mapped_column(Text, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    status: Mapped[str] = mapped_column(String(20), default="CONNECTED", index=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    publish_jobs: Mapped[list["PublishJob"]] = relationship(back_populates="account")


class OAuthState(Base):
    """Single-use CSRF state for an in-flight OAuth authorization."""

    __tablename__ = "oauth_states"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("oas"))
    platform: Mapped[str] = mapped_column(String(20), index=True)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    redirect_uri: Mapped[str] = mapped_column(Text, default="")
    return_path: Mapped[str] = mapped_column(String(300), default="/settings")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PublishJob(Base):
    """A durable, idempotent upload job for one clip and one platform.

    ``idempotency_key`` combines the clip id, platform and render fingerprint so
    a retry reuses the same row. A re-render produces a new fingerprint and
    therefore a new job, which is the only case where uploading again is valid.
    """

    __tablename__ = "publish_jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("pub"))
    clip_id: Mapped[str] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Snapshot so history still shows which account published after a disconnect.
    account_label: Mapped[str] = mapped_column(String(200), default="")
    platform: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="QUEUED")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(String(500), default="")

    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    remote_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    remote_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    cancel_requested: Mapped[bool] = mapped_column(default=False)

    idempotency_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    render_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    # Provider-specific resume data: YouTube session URI / bytes sent, or an
    # Instagram container id and whether media_publish was requested.
    resume_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    history_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    clip: Mapped[Clip] = relationship(back_populates="publish_jobs")
    account: Mapped[SocialAccount | None] = relationship(back_populates="publish_jobs")

    __table_args__ = (
        Index("ix_publish_jobs_clip_platform", "clip_id", "platform"),
        Index("ix_publish_jobs_status_due", "status", "next_attempt_at"),
    )


class AutoProcessRun(Base):
    """One optional auto process & publish pass over a project.

    The run is the durable orchestration record. It stores the user's config so
    an interrupted backend can resume without the frontend, and it keeps the
    ordered list of clips that belong to this pass. Clip-level work lives in
    :class:`AutoProcessClip` so one clip can fail without touching the others.
    """

    __tablename__ = "auto_process_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("apr"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="QUEUED")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(String(500), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)

    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    total_clips: Mapped[int] = mapped_column(Integer, default=0)
    completed_clips: Mapped[int] = mapped_column(Integer, default=0)
    failed_clips: Mapped[int] = mapped_column(Integer, default=0)
    # Set when the run has to wait for the normal analysis pipeline before it
    # can snapshot clips.
    analysis_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    clips: Mapped[list["AutoProcessClip"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="AutoProcessClip.position"
    )


class AutoProcessClip(Base):
    """Per-clip stage state for an :class:`AutoProcessRun`.

    Channel columns (``caption_status``, ``render_status``, ``metadata_status``,
    ``youtube_status``, ``instagram_status``) are deliberately independent: a
    YouTube rejection must not hide a successful Instagram upload.
    """

    __tablename__ = "auto_process_clips"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("apc"))
    run_id: Mapped[str] = mapped_column(
        ForeignKey("auto_process_runs.id", ondelete="CASCADE"), index=True
    )
    clip_id: Mapped[str] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)

    status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="PENDING")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(String(500), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)

    render_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    youtube_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    instagram_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)

    caption_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    render_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    metadata_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    youtube_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    instagram_status: Mapped[str] = mapped_column(String(20), default="PENDING")

    youtube_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    instagram_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # The exact render payload used for this clip. Persisted so a resume or a
    # re-render keeps the same captions and aspect ratio.
    render_settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    # Set when the user explicitly confirms a public upload for this clip, even
    # if the run-level config did not pre-confirm it.
    publish_confirmed: Mapped[bool] = mapped_column(default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    run: Mapped[AutoProcessRun] = relationship(back_populates="clips")

    __table_args__ = (
        UniqueConstraint("run_id", "clip_id", name="uq_auto_process_clip"),
        Index("ix_auto_process_clips_run_status", "run_id", "status"),
    )


# ---------------------------------------------------------------------------
# Live clipping
# ---------------------------------------------------------------------------


class LiveStreamSession(Base):
    """One monitored live stream.

    The row is the durable session record. Runtime objects (FFmpeg segment
    capture, chat source, pulse detector) live in ``services.live.manager`` and
    are rebuilt from this row after a backend restart. Status is only promoted
    to ``CONNECTED`` after FFmpeg has produced real segments.
    """

    __tablename__ = "live_stream_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("lvs"))
    user_id: Mapped[str] = mapped_column(String(40), default="local", index=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(20), index=True)  # youtube | twitch | hls
    title: Mapped[str] = mapped_column(String(300), default="")
    stream_title: Mapped[str] = mapped_column(String(300), default="")
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    preview_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(String(30), default="CONNECTING", index=True)
    chat_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    chat_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)

    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    duration: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    clips: Mapped[list["LiveClip"]] = relationship(back_populates="session", cascade="all, delete-orphan")
    events: Mapped[list["ChatActivityEvent"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    moments: Mapped[list["ViralMomentDetection"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_live_sessions_user_status", "user_id", "status"),
    )


class LiveClip(Base):
    """A clip captured from a live stream.

    ``project_id``/``clip_id`` point at a hidden Project + Clip pair so the
    existing editor, renderer, captioning and publishing flows are reused
    without modification. ``file_path`` is the raw captured MP4 and is kept
    even after the stream ends.
    """

    __tablename__ = "live_clips"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("lvc"))
    session_id: Mapped[str] = mapped_column(
        ForeignKey("live_stream_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(40), default="local", index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[str] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)

    title: Mapped[str] = mapped_column(String(300), default="Live clip")
    platform: Mapped[str] = mapped_column(String(20), index=True)
    stream_title: Mapped[str] = mapped_column(String(300), default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(20), default="auto")  # auto | manual

    start_offset: Mapped[float] = mapped_column(Float, default=0.0)
    end_offset: Mapped[float] = mapped_column(Float, default=0.0)
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    viral_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    potential: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    signals_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    status: Mapped[str] = mapped_column(String(20), default="PROCESSING", index=True)
    processing_status: Mapped[str] = mapped_column(String(30), default="QUEUED")
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    file_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    session: Mapped[LiveStreamSession] = relationship(back_populates="clips")
    project: Mapped[Project] = relationship()
    clip: Mapped[Clip] = relationship()

    __table_args__ = (
        Index("ix_live_clips_session_created", "session_id", "created_at"),
        Index("ix_live_clips_platform_score", "platform", "viral_score"),
    )


class ChatActivityEvent(Base):
    """A persisted chat message used by the dashboard and pulse detector."""

    __tablename__ = "chat_activity_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("lce"))
    session_id: Mapped[str] = mapped_column(
        ForeignKey("live_stream_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(40), default="local", index=True)
    at: Mapped[float] = mapped_column(Float, default=0.0)  # seconds since capture epoch
    author: Mapped[str] = mapped_column(String(160), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(20), default="message")  # message | reaction | system
    emojis_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    session: Mapped[LiveStreamSession] = relationship(back_populates="events")

    __table_args__ = (
        Index("ix_chat_events_session_at", "session_id", "at"),
    )


class ViralMomentDetection(Base):
    """A multi-signal chat spike. Clips reference the moment that created them."""

    __tablename__ = "viral_moment_detections"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("lvm"))
    session_id: Mapped[str] = mapped_column(
        ForeignKey("live_stream_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(40), default="local", index=True)
    at: Mapped[float] = mapped_column(Float, default=0.0)
    window_start: Mapped[float] = mapped_column(Float, default=0.0)
    window_end: Mapped[float] = mapped_column(Float, default=0.0)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    potential: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    signals_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Clip-generation outcome. ``reason`` always keeps the detection
    # explanation; ``error`` explains why a moment was skipped or failed.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    keywords_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    participant_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="DETECTED", index=True)
    live_clip_id: Mapped[str | None] = mapped_column(
        ForeignKey("live_clips.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    session: Mapped[LiveStreamSession] = relationship(back_populates="moments")

    __table_args__ = (
        Index("ix_viral_moments_session_at", "session_id", "at"),
        Index("ix_viral_moments_session_status", "session_id", "status"),
    )


class MomentDecisionEvent(Base):
    """Append-only audit record for one decision or user feedback action.

    These rows are deliberately not foreign keys: a deleted clip must still
    contribute context without every deletion becoming a definitive negative
    label. Future ranking models can join them with feature snapshots captured
    in ``before_json``/``after_json``.
    """

    __tablename__ = "moment_decision_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: _uuid("mde"))
    event_type: Mapped[str] = mapped_column(String(40), index=True)
    decision: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(20), default="user")  # user | auto | system
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    project_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    clip_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    live_clip_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    moment_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)

    before_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    after_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AutoEditSettingsRow(Base):
    """Single persisted Auto Edit & Upload preference document."""

    __tablename__ = "auto_edit_settings"

    id: Mapped[str] = mapped_column(String(20), primary_key=True, default="global")
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

