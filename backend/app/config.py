"""Application configuration.

All configuration is environment driven. Values are validated at import time so
misconfiguration fails fast and loudly instead of producing confusing runtime
errors deep inside a worker thread.
"""

from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: str = Field(default="development", alias="CLIPFORGE_ENV")

    storage_root: str = Field(default="./storage", alias="STORAGE_ROOT")
    database_url: str = Field(default="", alias="DATABASE_URL")
    max_upload_mb: int = Field(default=4096, alias="MAX_UPLOAD_MB", gt=0)
    # Headroom kept free on the storage drive. Renders need roughly the size of
    # the source clip plus temp space; a huge margin makes small SSDs unusable.
    disk_safety_margin_mb: int = Field(default=512, alias="DISK_SAFETY_MARGIN_MB", ge=0)
    # Highest source resolution yt-dlp will fetch for URL imports. 2160 keeps
    # the crop sharp without downloading 8K files. Set 0 for no limit.
    download_max_height: int = Field(default=2160, alias="DOWNLOAD_MAX_HEIGHT", ge=0, le=4320)
    max_video_duration_sec: int = Field(default=14400, alias="MAX_VIDEO_DURATION_SEC", gt=0)
    min_video_duration_sec: int = Field(default=5, alias="MIN_VIDEO_DURATION_SEC", gt=0)
    allowed_extensions: str = Field(
        default=".mp4,.mov,.mkv,.webm,.avi,.m4v,.mpg,.mpeg,.ts",
        alias="ALLOWED_EXTENSIONS",
    )

    ffmpeg_binary: str = Field(default="ffmpeg", alias="FFMPEG_BINARY")
    ffprobe_binary: str = Field(default="ffprobe", alias="FFPROBE_BINARY")
    ffmpeg_timeout_sec: int = Field(default=3600, alias="FFMPEG_TIMEOUT_SEC", gt=0)

    whisper_model: str = Field(default="small", alias="WHISPER_MODEL")
    whisper_device: str = Field(default="auto", alias="WHISPER_DEVICE")
    whisper_compute_type: str = Field(default="auto", alias="WHISPER_COMPUTE_TYPE")
    whisper_beam_size: int = Field(default=5, alias="WHISPER_BEAM_SIZE", ge=1, le=10)
    whisper_language: str = Field(default="", alias="WHISPER_LANGUAGE")

    llm_provider: str = Field(default="ollama", alias="LLM_PROVIDER")
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="qwen2.5:3b", alias="OLLAMA_MODEL")
    ollama_fallback_model: str = Field(default="qwen3:0.6b", alias="OLLAMA_FALLBACK_MODEL")
    ollama_num_ctx: int = Field(default=4096, alias="OLLAMA_NUM_CTX", ge=1024, le=32768)
    ollama_num_gpu: int = Field(default=-1, alias="OLLAMA_NUM_GPU", ge=-1, le=999)
    ollama_keep_alive: str = Field(default="5m", alias="OLLAMA_KEEP_ALIVE", max_length=32)
    llm_timeout_sec: int = Field(default=420, alias="LLM_TIMEOUT_SEC", gt=0)
    llm_max_tokens: int = Field(default=1600, alias="LLM_MAX_TOKENS", ge=256, le=8000)
    llm_fallback_on_timeout: bool = Field(default=True, alias="LLM_FALLBACK_ON_TIMEOUT")
    llm_temperature: float = Field(default=0.35, alias="LLM_TEMPERATURE", ge=0, le=2)
    openai_base_url: str = Field(default="https://api.openai.com/v1", alias="OPENAI_BASE_URL")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")

    # Mood-aware captions. An optional dedicated model (for example qwen3:4b)
    # is health-checked once and only used when it is installed. Otherwise the
    # default provider is reused, so no extra model is loaded.
    mood_detection_enabled: bool = Field(default=True, alias="MOOD_DETECTION_ENABLED")
    mood_model: str = Field(default="", alias="MOOD_MODEL")

    target_clip_min_sec: float = Field(default=20.0, alias="TARGET_CLIP_MIN_SEC", gt=0)
    target_clip_max_sec: float = Field(default=60.0, alias="TARGET_CLIP_MAX_SEC", gt=0)
    max_candidates: int = Field(default=12, alias="MAX_CANDIDATES", ge=1, le=60)
    # Low / Balanced / High discovery budget for recorded video. The legacy
    # MAX_CANDIDATES cap is still respected after the multiplier is applied.
    detection_sensitivity: str = Field(default="balanced", alias="DETECTION_SENSITIVITY")
    media_signal_cache_size: int = Field(default=600, alias="MEDIA_SIGNAL_CACHE_SIZE", ge=32, le=5000)
    llm_chunk_chars: int = Field(default=9000, alias="LLM_CHUNK_CHARS", ge=2000)
    llm_chunk_seconds: float = Field(default=420.0, alias="LLM_CHUNK_SECONDS", gt=30)
    llm_chunk_overlap_sec: float = Field(default=45.0, alias="LLM_CHUNK_OVERLAP_SEC", ge=0)

    render_workers: int = Field(default=1, alias="RENDER_WORKERS", ge=1, le=4)
    render_fps: int = Field(default=30, alias="RENDER_FPS", ge=15, le=60)
    render_crf: int = Field(default=18, alias="RENDER_CRF", ge=12, le=32)
    render_preset: str = Field(default="medium", alias="RENDER_PRESET")
    render_audio_bitrate: str = Field(default="256k", alias="RENDER_AUDIO_BITRATE")
    # Mild sharpening compensates for upscaling a 9:16 crop taken from a lower
    # resolution source. Set to 0 to disable.
    render_sharpen: float = Field(default=0.4, alias="RENDER_SHARPEN", ge=0, le=2)
    preview_max_width: int = Field(default=1080, alias="PREVIEW_MAX_WIDTH", ge=320, le=2160)
    preview_crf: int = Field(default=22, alias="PREVIEW_CRF", ge=16, le=32)
    reframe_sample_fps: float = Field(default=1.5, alias="REFRAME_SAMPLE_FPS", gt=0.1, le=10)
    caption_font: str = Field(default="Arial", alias="CAPTION_FONT")
    music_volume: float = Field(default=0.12, alias="MUSIC_VOLUME", ge=0, le=1)

    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )

    # ------------------------------------------------------------------
    # Public URLs / OAuth
    # ------------------------------------------------------------------
    # PUBLIC_BASE_URL is the externally reachable origin of this backend. It is
    # required for Instagram because Meta fetches the rendered MP4 over HTTPS.
    # Example: https://clipping.example.com or an ngrok HTTPS tunnel.
    public_base_url: str = Field(default="", alias="PUBLIC_BASE_URL")
    # Used for OAuth callbacks and for redirecting the browser back to the UI.
    backend_base_url: str = Field(default="http://localhost:8000", alias="BACKEND_BASE_URL")
    frontend_base_url: str = Field(default="http://localhost:5173", alias="FRONTEND_BASE_URL")

    # Encrypts OAuth tokens at rest. When empty, a random secret is generated
    # once under STORAGE_ROOT and reused. Set it explicitly in production so a
    # lost storage volume does not invalidate every connected account.
    app_secret_key: str = Field(default="", alias="APP_SECRET_KEY")
    token_encryption_key: str = Field(default="", alias="TOKEN_ENCRYPTION_KEY")

    oauth_state_ttl_sec: int = Field(default=600, alias="OAUTH_STATE_TTL_SEC", ge=60, le=3600)

    youtube_client_id: str = Field(default="", alias="YOUTUBE_CLIENT_ID")
    youtube_client_secret: str = Field(default="", alias="YOUTUBE_CLIENT_SECRET")
    youtube_redirect_uri: str = Field(default="", alias="YOUTUBE_REDIRECT_URI")

    instagram_app_id: str = Field(default="", alias="INSTAGRAM_APP_ID")
    instagram_app_secret: str = Field(default="", alias="INSTAGRAM_APP_SECRET")
    instagram_redirect_uri: str = Field(default="", alias="INSTAGRAM_REDIRECT_URI")
    instagram_graph_version: str = Field(default="v23.0", alias="INSTAGRAM_GRAPH_VERSION")

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------
    publishing_poll_sec: float = Field(default=1.0, alias="PUBLISHING_POLL_SEC", gt=0.1, le=30)
    publishing_max_workers: int = Field(default=4, alias="PUBLISHING_MAX_WORKERS", ge=1, le=8)
    publishing_max_attempts: int = Field(default=4, alias="PUBLISHING_MAX_ATTEMPTS", ge=1, le=10)
    publishing_retry_base_sec: float = Field(default=5.0, alias="PUBLISHING_RETRY_BASE_SEC", ge=1)
    publishing_retry_max_sec: float = Field(default=300.0, alias="PUBLISHING_RETRY_MAX_SEC", ge=5)
    # The auto process scheduler advances durable runs. It is intentionally
    # slower than the publishing poll: each tick may queue renders and metadata.
    auto_process_poll_sec: float = Field(default=2.0, alias="AUTO_PROCESS_POLL_SEC", gt=0.1, le=60)
    youtube_upload_chunk_bytes: int = Field(
        default=8 * 1024 * 1024, alias="YOUTUBE_UPLOAD_CHUNK_BYTES", ge=256 * 1024, le=64 * 1024 * 1024
    )
    # In-process retries for a single resumable-upload request. The job-level
    # retry (publishing_max_attempts) still handles failures that outlive these.
    youtube_upload_max_retries: int = Field(
        default=5, alias="YOUTUBE_UPLOAD_MAX_RETRIES", ge=1, le=10
    )
    youtube_upload_retry_base_sec: float = Field(
        default=1.5, alias="YOUTUBE_UPLOAD_RETRY_BASE_SEC", ge=0.1
    )
    youtube_upload_retry_max_sec: float = Field(
        default=30.0, alias="YOUTUBE_UPLOAD_RETRY_MAX_SEC", ge=1
    )
    youtube_upload_timeout_sec: float = Field(
        default=120.0, alias="YOUTUBE_UPLOAD_TIMEOUT_SEC", ge=10, le=600
    )
    youtube_upload_connect_timeout_sec: float = Field(
        default=15.0, alias="YOUTUBE_UPLOAD_CONNECT_TIMEOUT_SEC", ge=5, le=120
    )
    youtube_privacy_default: str = Field(default="private", alias="YOUTUBE_PRIVACY_DEFAULT")
    youtube_category_default: str = Field(default="22", alias="YOUTUBE_CATEGORY_DEFAULT")
    youtube_shorts_max_sec: int = Field(default=180, alias="YOUTUBE_SHORTS_MAX_SEC", ge=15, le=600)
    instagram_poll_interval_sec: float = Field(default=5.0, alias="INSTAGRAM_POLL_INTERVAL_SEC", ge=1)
    instagram_poll_timeout_sec: int = Field(default=900, alias="INSTAGRAM_POLL_TIMEOUT_SEC", ge=60, le=3600)
    instagram_max_file_mb: int = Field(default=1000, alias="INSTAGRAM_MAX_FILE_MB", ge=1)
    instagram_share_to_feed_default: bool = Field(default=True, alias="INSTAGRAM_SHARE_TO_FEED_DEFAULT")
    # Signed media URLs must outlive the longest plausible container processing
    # window. Meta downloads the file once it starts, so 1 hour is ample.
    media_url_ttl_sec: int = Field(default=3600, alias="MEDIA_URL_TTL_SEC", ge=60, le=86400)

    # ------------------------------------------------------------------
    # Live clipping
    # ------------------------------------------------------------------
    # Live capture is intentionally conservative: short segments keep the
    # rolling buffer cheap and let a clip start close to the triggering chat
    # spike. All values can be overridden per session from the UI.
    live_enabled: bool = Field(default=True, alias="LIVE_ENABLED")
    live_segment_sec: float = Field(default=3.0, alias="LIVE_SEGMENT_SEC", ge=2, le=4)
    live_buffer_seconds: float = Field(default=120.0, alias="LIVE_BUFFER_SECONDS", ge=30, le=600)
    live_pre_event_sec: float = Field(default=40.0, alias="LIVE_PRE_EVENT_SEC", ge=5, le=120)
    live_post_event_sec: float = Field(default=10.0, alias="LIVE_POST_EVENT_SEC", ge=2, le=60)
    live_min_viral_score: float = Field(default=65.0, alias="LIVE_MIN_VIRAL_SCORE", ge=1, le=100)
    live_sensitivity: float = Field(default=0.5, alias="LIVE_SENSITIVITY", ge=0, le=1)
    # Human-friendly companion to the numeric value above. Old configs that
    # only carry LIVE_SENSITIVITY keep working.
    live_sensitivity_level: str = Field(default="balanced", alias="LIVE_SENSITIVITY_LEVEL")
    live_auto_clip_default: bool = Field(default=True, alias="LIVE_AUTO_CLIP_DEFAULT")
    live_chat_poll_sec: float = Field(default=1.5, alias="LIVE_CHAT_POLL_SEC", ge=0.5, le=10)
    # YouTube Data API calls are quota-billed. Keep this separate from the
    # Twitch IRC cadence so a long stream cannot silently burn the daily quota.
    live_youtube_chat_poll_sec: float = Field(
        default=5.0, alias="LIVE_YOUTUBE_CHAT_POLL_SEC", ge=1.0, le=30
    )
    live_heartbeat_sec: float = Field(default=1.5, alias="LIVE_HEARTBEAT_SEC", ge=0.5, le=10)
    live_cleanup_sec: float = Field(default=30.0, alias="LIVE_CLEANUP_SEC", ge=5, le=300)
    live_max_sessions: int = Field(default=2, alias="LIVE_MAX_SESSIONS", ge=1, le=8)
    live_manual_max_sec: float = Field(default=180.0, alias="LIVE_MANUAL_MAX_SEC", ge=10, le=600)
    live_manual_default_sec: float = Field(default=60.0, alias="LIVE_MANUAL_DEFAULT_SEC", ge=5, le=600)
    live_spike_cooldown_sec: float = Field(default=25.0, alias="LIVE_SPIKE_COOLDOWN_SEC", ge=0, le=300)
    live_spike_merge_sec: float = Field(default=8.0, alias="LIVE_SPIKE_MERGE_SEC", ge=0, le=120)
    live_buffer_retention_sec: float = Field(default=300.0, alias="LIVE_BUFFER_RETENTION_SEC", ge=60, le=3600)
    live_resolve_timeout_sec: int = Field(default=60, alias="LIVE_RESOLVE_TIMEOUT_SEC", ge=10, le=300)
    live_chat_history_limit: int = Field(default=2000, alias="LIVE_CHAT_HISTORY_LIMIT", ge=100, le=20000)
    live_chat_window_sec: float = Field(default=12.0, alias="LIVE_CHAT_WINDOW_SEC", ge=5, le=60)
    live_pulse_interval_sec: float = Field(default=2.0, alias="LIVE_PULSE_INTERVAL_SEC", ge=0.5, le=10)
    # Media signals are decoded on their own thread so a slow FFmpeg probe can
    # never delay pulse scoring. The sampler keeps the most recent result.
    live_signal_sample_interval_sec: float = Field(
        default=1.0, alias="LIVE_SIGNAL_SAMPLE_INTERVAL_SEC", ge=0.25, le=10
    )
    # Bounded auto-clip queue. When it fills, the lowest-score pending moment is
    # skipped so a sudden burst cannot build an unbounded backlog.
    live_clip_queue_maxsize: int = Field(default=8, alias="LIVE_CLIP_QUEUE_MAXSIZE", ge=1, le=64)
    live_media_cache_size: int = Field(default=600, alias="LIVE_MEDIA_CACHE_SIZE", ge=32, le=5000)
    live_segment_stall_sec: float = Field(default=20.0, alias="LIVE_SEGMENT_STALL_SEC", ge=5, le=120)
    live_reconnect_max_delay_sec: float = Field(default=30.0, alias="LIVE_RECONNECT_MAX_DELAY_SEC", ge=2, le=300)

    @field_validator("llm_provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        allowed = {"ollama", "openai"}
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"LLM_PROVIDER must be one of {sorted(allowed)}, got {value!r}")
        return normalized

    @field_validator("render_preset")
    @classmethod
    def _validate_preset(cls, value: str) -> str:
        allowed = {
            "ultrafast",
            "superfast",
            "veryfast",
            "faster",
            "fast",
            "medium",
            "slow",
            "slower",
            "veryslow",
        }
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"RENDER_PRESET must be one of {sorted(allowed)}, got {value!r}")
        return normalized

    @field_validator("whisper_device")
    @classmethod
    def _validate_device(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("WHISPER_DEVICE must be auto, cpu or cuda")
        return normalized

    @field_validator("youtube_privacy_default")
    @classmethod
    def _validate_privacy(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"private", "unlisted", "public"}:
            raise ValueError("YOUTUBE_PRIVACY_DEFAULT must be private, unlisted or public")
        return normalized

    @field_validator("instagram_graph_version")
    @classmethod
    def _validate_graph_version(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized.startswith("v") or not normalized[1:].replace(".", "").isdigit():
            raise ValueError("INSTAGRAM_GRAPH_VERSION must look like v23.0")
        return normalized

    @field_validator("public_base_url", "backend_base_url", "frontend_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return (value or "").strip().rstrip("/")

    @property
    def storage_path(self) -> Path:
        root = Path(self.storage_root)
        if not root.is_absolute():
            root = (BACKEND_DIR / root).resolve()
        return root

    @property
    def uploads_dir(self) -> Path:
        return self.storage_path / "uploads"

    @property
    def audio_dir(self) -> Path:
        return self.storage_path / "audio"

    @property
    def transcripts_dir(self) -> Path:
        return self.storage_path / "transcripts"

    @property
    def clips_dir(self) -> Path:
        return self.storage_path / "clips"

    @property
    def thumbnails_dir(self) -> Path:
        return self.storage_path / "thumbnails"

    @property
    def publish_thumbnails_dir(self) -> Path:
        """User-supplied YouTube thumbnails, kept apart from auto thumbnails."""
        return self.storage_path / "publish-thumbnails"

    @property
    def exports_dir(self) -> Path:
        return self.storage_path / "exports"

    @property
    def music_dir(self) -> Path:
        return self.storage_path / "music"

    @property
    def logs_dir(self) -> Path:
        return self.storage_path / "logs"

    @property
    def jobs_log_dir(self) -> Path:
        return self.logs_dir / "jobs"

    @property
    def live_dir(self) -> Path:
        return self.storage_path / "live"

    @property
    def live_buffer_dir(self) -> Path:
        """Temporary segment storage. Cleaned aggressively and never holds clips."""
        return self.live_dir / "buffer"

    @property
    def live_clips_dir(self) -> Path:
        """Raw per-clip source files. These survive buffer cleanup."""
        return self.live_dir / "clips"

    @property
    def live_thumbnails_dir(self) -> Path:
        return self.live_dir / "thumbnails"

    @property
    def extension_set(self) -> set[str]:
        return {part.strip().lower() for part in self.allowed_extensions.split(",") if part.strip()}

    @property
    def cors_origin_list(self) -> list[str]:
        return [part.strip() for part in self.cors_origins.split(",") if part.strip()]

    @property
    def public_origin(self) -> str:
        """Origin providers should use to reach this backend."""
        return self.public_base_url or self.backend_base_url

    @property
    def secrets_path(self) -> Path:
        return self.storage_path / ".app_secret"

    @property
    def youtube_configured(self) -> bool:
        return bool(self.youtube_client_id and self.youtube_client_secret)

    @property
    def instagram_configured(self) -> bool:
        return bool(self.instagram_app_id and self.instagram_app_secret)

    @property
    def instagram_media_ready(self) -> bool:
        """Instagram requires a public HTTPS origin for its media fetcher."""
        return bool(self.public_base_url.lower().startswith("https://"))

    def oauth_callback_url(self, platform: str) -> str:
        override = self.youtube_redirect_uri if platform == "youtube" else self.instagram_redirect_uri
        if override:
            return override.rstrip("/")
        return f"{self.public_origin}/api/accounts/{platform}/callback"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = self.storage_path / "clipforge.db"
        return f"sqlite:///{db_path.as_posix()}"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_directories(self) -> None:
        for directory in (
            self.storage_path,
            self.uploads_dir,
            self.audio_dir,
            self.transcripts_dir,
            self.clips_dir,
            self.thumbnails_dir,
            self.publish_thumbnails_dir,
            self.exports_dir,
            self.music_dir,
            self.logs_dir,
            self.jobs_log_dir,
            self.live_dir,
            self.live_buffer_dir,
            self.live_clips_dir,
            self.live_thumbnails_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def ffmpeg_available(self) -> bool:
        return shutil.which(self.ffmpeg_binary) is not None

    def ffprobe_available(self) -> bool:
        return shutil.which(self.ffprobe_binary) is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()  # type: ignore[call-arg]
    settings.ensure_directories()
    return settings


settings = get_settings()
