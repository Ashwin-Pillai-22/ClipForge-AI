"""Publishing API schemas.

The two platforms intentionally have different metadata models. Instagram has
no title or video-tag field for Reels, so hashtags and keywords are folded into
the caption rather than pretending to upload them separately.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.accounts import AccountOut, SocialPlatform
from app.schemas.metadata import clean_hashtags, clean_list, split_list

PublishStatus = Literal["QUEUED", "UPLOADING", "PROCESSING", "PUBLISHED", "FAILED", "CANCELLED"]
YouTubePrivacy = Literal["private", "unlisted", "public"]

YOUTUBE_CATEGORIES: list[dict[str, str]] = [
    {"id": "1", "label": "Film & Animation"},
    {"id": "2", "label": "Autos & Vehicles"},
    {"id": "10", "label": "Music"},
    {"id": "15", "label": "Pets & Animals"},
    {"id": "17", "label": "Sports"},
    {"id": "19", "label": "Travel & Events"},
    {"id": "20", "label": "Gaming"},
    {"id": "22", "label": "People & Blogs"},
    {"id": "23", "label": "Comedy"},
    {"id": "24", "label": "Entertainment"},
    {"id": "25", "label": "News & Politics"},
    {"id": "26", "label": "Howto & Style"},
    {"id": "27", "label": "Education"},
    {"id": "28", "label": "Science & Technology"},
    {"id": "29", "label": "Nonprofits & Activism"},
]
YOUTUBE_CATEGORY_IDS = {item["id"] for item in YOUTUBE_CATEGORIES}

CATEGORY_BY_CLIP_CATEGORY = {
    "comedy": "23",
    "funny": "23",
    "education": "27",
    "educational": "27",
    "entertainment": "24",
    "news": "25",
    "politics": "25",
    "sports": "17",
    "tech": "28",
    "technology": "28",
    "science": "28",
    "music": "10",
    "gaming": "20",
    "lifestyle": "22",
    "business": "27",
    "health": "26",
    "food": "26",
    "travel": "19",
}

MAX_YOUTUBE_TAGS_CHARS = 500
MAX_INSTAGRAM_CAPTION = 2200
MAX_INSTAGRAM_HASHTAGS = 30
_MENTION_RE = re.compile(r"^@[A-Za-z0-9._]{1,30}$")


def _fit_youtube_tags(value: Any) -> list[str]:
    tags = clean_list([str(item).lstrip("#").strip() for item in split_list(value)], max_items=20, max_chars=60)
    fitted: list[str] = []
    used = 0
    for tag in tags:
        # YouTube counts the comma-separated length against 500 characters.
        extra = len(tag) + (2 if fitted else 0)
        if used + extra > MAX_YOUTUBE_TAGS_CHARS:
            break
        fitted.append(tag)
        used += extra
    return fitted


class YouTubeMetadata(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    # Display-only copy for history/previews. YouTube uses ``title`` for the
    # real upload field, but keeping both named fields makes API consumers
    # symmetric across platforms.
    display_title: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=5000)
    tags: list[str] = Field(default_factory=list)
    category_id: str = "22"
    privacy_status: YouTubePrivacy = "private"
    made_for_kids: bool = False
    # Upload the custom thumbnail chosen in the dialog. When false, or when no
    # custom image exists, the auto-generated clip thumbnail is used.
    use_custom_thumbnail: bool = True

    @field_validator("title", "description", "display_title", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> str:
        return " ".join(str(value or "").split())

    @field_validator("tags", mode="before")
    @classmethod
    def _clean_tags(cls, value: Any) -> list[str]:
        return _fit_youtube_tags(value)

    @field_validator("category_id")
    @classmethod
    def _validate_category(cls, value: str) -> str:
        normalized = str(value or "22").strip()
        if normalized not in YOUTUBE_CATEGORY_IDS:
            raise ValueError("Unknown YouTube category id")
        return normalized


class InstagramMetadata(BaseModel):
    caption: str = Field(default="", max_length=MAX_INSTAGRAM_CAPTION)
    # Instagram Reels have no separate title field. This generated label is
    # stored with the payload so publishing history can show a relevant title;
    # it is never sent to Instagram.
    display_title: str = Field(default="", max_length=100)
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    share_to_feed: bool = True

    @field_validator("caption", mode="before")
    @classmethod
    def _clean_caption(cls, value: Any) -> str:
        text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = [" ".join(line.split()) for line in text.split("\n")]
        cleaned: list[str] = []
        previous_blank = False
        for line in lines:
            if line:
                cleaned.append(line)
                previous_blank = False
            elif not previous_blank:
                cleaned.append("")
                previous_blank = True
        return "\n".join(cleaned).strip()[:MAX_INSTAGRAM_CAPTION]

    @field_validator("display_title", mode="before")
    @classmethod
    def _clean_display_title(cls, value: Any) -> str:
        return " ".join(str(value or "").split())[:100]

    @field_validator("hashtags", mode="before")
    @classmethod
    def _clean_tags(cls, value: Any) -> list[str]:
        return clean_hashtags(value)[:MAX_INSTAGRAM_HASHTAGS]

    @field_validator("mentions", mode="before")
    @classmethod
    def _clean_mentions(cls, value: Any) -> list[str]:
        mentions: list[str] = []
        seen: set[str] = set()
        for item in split_list(value):
            mention = item if item.startswith("@") else f"@{item}"
            mention = mention.strip().rstrip(".,;:")
            if not _MENTION_RE.match(mention):
                raise ValueError(f"Invalid Instagram mention: {item!r}")
            key = mention.casefold()
            if key in seen:
                continue
            seen.add(key)
            mentions.append(mention)
        return mentions[:20]


class PublishRequest(BaseModel):
    platforms: list[SocialPlatform] = Field(min_length=1, max_length=2)
    youtube: YouTubeMetadata | None = None
    instagram: InstagramMetadata | None = None
    # Public uploads require an explicit acknowledgement from the user.
    confirm_public: bool = False

    @model_validator(mode="after")
    def _require_metadata(self) -> "PublishRequest":
        if len(set(self.platforms)) != len(self.platforms):
            raise ValueError("Each platform can only be selected once")
        if "youtube" in self.platforms and self.youtube is None:
            raise ValueError("YouTube metadata is required when publishing to YouTube")
        if "instagram" in self.platforms and self.instagram is None:
            raise ValueError("Instagram metadata is required when publishing to Instagram")
        return self


class CompatibilityOut(BaseModel):
    platform: SocialPlatform
    ok: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    size_bytes: int | None = None
    aspect_ratio: float | None = None


class PublishJobOut(BaseModel):
    id: str
    clip_id: str
    project_id: str | None = None
    project_title: str | None = None
    clip_title: str
    clip_thumbnail_url: str | None = None
    clip_video_url: str | None = None
    platform: SocialPlatform
    status: PublishStatus
    stage: str = ""
    progress: float = 0.0
    message: str = ""
    account_id: str | None = None
    account_username: str | None = None
    account_display_name: str | None = None
    account_avatar_url: str | None = None
    account_label: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    display_title: str | None = None
    editing_preset: str | None = None
    remote_id: str | None = None
    remote_url: str | None = None
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    attempts: int = 0
    retry_count: int = 0
    max_attempts: int = 4
    cancel_requested: bool = False
    can_retry: bool = False
    can_cancel: bool = False
    next_attempt_at: datetime | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    published_at: datetime | None = None


class PublishListOut(BaseModel):
    items: list[PublishJobOut]
    total: int


class PublishResponse(BaseModel):
    items: list[PublishJobOut]
    message: str


class PublishDefaultsOut(BaseModel):
    clip_id: str
    project_id: str
    project_title: str
    clip_title: str
    clip_duration: float
    thumbnail_url: str | None = None
    custom_thumbnail_url: str | None = None
    video_url: str | None = None
    rendered: bool
    render_fingerprint: str
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None
    accounts: list[AccountOut] = Field(default_factory=list)
    youtube: YouTubeMetadata
    instagram: InstagramMetadata
    youtube_compatibility: CompatibilityOut
    instagram_compatibility: CompatibilityOut
    youtube_categories: list[dict[str, str]] = Field(default_factory=list)
    public_base_url_configured: bool = False
    instagram_media_ready: bool = False
    existing_jobs: list[PublishJobOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
