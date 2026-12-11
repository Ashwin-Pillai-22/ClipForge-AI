"""Upload metadata schemas.

The local LLM returns a small structured object (titles, description, tags,
keywords, hashtags). Everything that reaches the database or the UI goes
through these models so malformed or hostile output can never leak through.

Two content models exist on purpose:

* :class:`MetadataDraft` is the contract for the model response and requires at
  least two title options.
* :class:`UploadMetadata` is the persisted, user-editable record. It carries
  provenance (model, prompt version, fingerprint) and lets the user keep a
  single title if they delete the others.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MetadataPlatform = Literal["youtube_shorts", "instagram_reels", "tiktok"]
MetadataStatus = Literal["NONE", "GENERATING", "COMPLETED", "FAILED"]

METADATA_PLATFORMS: tuple[str, ...] = ("youtube_shorts", "instagram_reels", "tiktok")
DEFAULT_METADATA_PLATFORM: MetadataPlatform = "youtube_shorts"

MAX_TITLES = 3
MAX_TAGS = 20
MAX_HASHTAGS = 20
MAX_KEYWORDS = 20
MAX_TITLE_CHARS = 120
MAX_DESCRIPTION_CHARS = 5000
MAX_TAG_CHARS = 60
MAX_KEYWORD_CHARS = 80

_LIST_SPLIT_RE = re.compile(r"[,\n;]+")
_HASHTAG_STRIP_RE = re.compile(r"[^0-9A-Za-z_]")


def split_list(value: Any) -> list[str]:
    """Coerce a model/UI value into a list of trimmed strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in _LIST_SPLIT_RE.split(value) if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def clean_list(value: Any, *, max_items: int, max_chars: int) -> list[str]:
    """Trim, drop empties, cap length and de-duplicate case-insensitively."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in split_list(value):
        text = " ".join(item.split())[:max_chars].strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
        if len(cleaned) >= max_items:
            break
    return cleaned


def normalize_hashtag(value: str) -> str:
    """Turn a loose model value into a usable ``#hashtag`` token."""
    text = str(value or "").strip().lstrip("#")
    text = "".join(part.capitalize() if index else part for index, part in enumerate(re.split(r"[\s\-]+", text)))
    text = _HASHTAG_STRIP_RE.sub("", text)
    return f"#{text}" if text else ""


def clean_hashtags(value: Any) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in split_list(value):
        tag = normalize_hashtag(item)
        if not tag or len(tag) < 2:
            continue
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(tag)
        if len(cleaned) >= MAX_HASHTAGS:
            break
    return cleaned


class KeywordGroups(BaseModel):
    """SEO keywords grouped by intent, never a single stuffed list."""

    model_config = ConfigDict(extra="ignore")

    primary: list[str] = Field(default_factory=list)
    secondary: list[str] = Field(default_factory=list)
    long_tail: list[str] = Field(default_factory=list)

    @field_validator("*", mode="before")
    @classmethod
    def _coerce(cls, value: Any) -> list[str]:
        return split_list(value)

    @field_validator("*")
    @classmethod
    def _clean(cls, value: list[str]) -> list[str]:
        return clean_list(value, max_items=MAX_KEYWORDS, max_chars=MAX_KEYWORD_CHARS)


class _MetadataContent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    titles: list[str] = Field(default_factory=list)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    keywords: KeywordGroups = Field(default_factory=KeywordGroups)
    hashtags: list[str] = Field(default_factory=list)

    @field_validator("titles", mode="before")
    @classmethod
    def _coerce_titles(cls, value: Any) -> list[str]:
        return split_list(value)

    @field_validator("titles")
    @classmethod
    def _clean_titles(cls, value: list[str]) -> list[str]:
        return clean_list(value, max_items=MAX_TITLES, max_chars=MAX_TITLE_CHARS)

    @field_validator("description", mode="before")
    @classmethod
    def _coerce_description(cls, value: Any) -> str:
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
        return "\n".join(cleaned).strip()

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        return value[:MAX_DESCRIPTION_CHARS].strip()

    @field_validator("tags", mode="before")
    @classmethod
    def _coerce_tags(cls, value: Any) -> list[str]:
        return split_list(value)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        # Tags are plain keywords. A model sometimes returns "#tag"; strip the
        # hash so YouTube's tag field and hashtag field stay distinct.
        stripped = [item.lstrip("#").strip() for item in value]
        return clean_list(stripped, max_items=MAX_TAGS, max_chars=MAX_TAG_CHARS)

    @field_validator("hashtags", mode="before")
    @classmethod
    def _coerce_hashtags(cls, value: Any) -> list[str]:
        return clean_hashtags(value)

    @field_validator("keywords", mode="before")
    @classmethod
    def _coerce_keywords(cls, value: Any) -> Any:
        if value is None:
            return {}
        return value


class MetadataDraft(_MetadataContent):
    """Validated model output. Requires multiple title options and a body."""

    @model_validator(mode="after")
    def _require_options(self) -> "MetadataDraft":
        if len(self.titles) < 2:
            raise ValueError("titles must contain at least 2 distinct options")
        if not self.description:
            raise ValueError("description must not be empty")
        return self


class UploadMetadata(_MetadataContent):
    """Persisted metadata shown in the Upload Metadata panel."""

    platform: MetadataPlatform = DEFAULT_METADATA_PLATFORM
    selected_title: int = Field(default=0, ge=0)
    model: str | None = None
    prompt_version: str = ""
    fingerprint: str = ""
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def _clamp_selection(self) -> "UploadMetadata":
        if not self.titles:
            raise ValueError("titles must contain at least 1 option")
        if not self.description:
            raise ValueError("description must not be empty")
        self.selected_title = min(self.selected_title, len(self.titles) - 1)
        return self

    @property
    def preferred_title(self) -> str:
        if not self.titles:
            return ""
        index = min(max(self.selected_title, 0), len(self.titles) - 1)
        return self.titles[index]


class MetadataUpdate(BaseModel):
    """Partial edit from the UI. Every field is optional."""

    titles: list[str] | None = None
    selected_title: int | None = Field(default=None, ge=0)
    description: str | None = None
    tags: list[str] | None = None
    keywords: KeywordGroups | None = None
    hashtags: list[str] | None = None


class MetadataGenerateRequest(BaseModel):
    force: bool = True
    platform: MetadataPlatform | None = None


class MetadataResponse(BaseModel):
    clip_id: str
    status: MetadataStatus = "NONE"
    error: str | None = None
    platform: MetadataPlatform = DEFAULT_METADATA_PLATFORM
    metadata: UploadMetadata | None = None
    message: str = ""
