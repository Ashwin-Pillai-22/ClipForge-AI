"""Map the existing AI upload metadata onto platform-specific payloads.

YouTube keeps title, description, tags and category separate. Instagram Reels
only accept a caption, so hashtags and keywords are folded into that caption.
"""

from __future__ import annotations

import re

from app.config import settings
from app.core.logging import get_logger
from app.db.models import Clip
from app.schemas.metadata import UploadMetadata, clean_hashtags, normalize_hashtag
from app.schemas.publishing import (
    CATEGORY_BY_CLIP_CATEGORY,
    MAX_INSTAGRAM_CAPTION,
    MAX_INSTAGRAM_HASHTAGS,
    InstagramMetadata,
    YouTubeMetadata,
)
from app.services.metadata_generator import parse_metadata

logger = get_logger("services.publishing.mapping")

_HASHTAG_TOKEN_RE = re.compile(r"#[0-9A-Za-z_]+")
_ONLY_HASHTAGS_RE = re.compile(r"^\s*(?:#[0-9A-Za-z_]+\s*)+$")


def _clip_metadata(clip: Clip) -> UploadMetadata | None:
    return parse_metadata(dict(clip.upload_metadata_json or {}))


def _youtube_title(metadata: UploadMetadata | None, clip: Clip) -> str:
    title = ""
    if metadata is not None:
        title = metadata.preferred_title
    title = " ".join((title or clip.title or "Untitled clip").split())
    if len(title) > 100:
        title = title[:99].rstrip(" ,.;:-") + "…"
    return title or "Untitled clip"


def _youtube_description(metadata: UploadMetadata | None, clip: Clip) -> str:
    if metadata is not None and metadata.description.strip():
        text = metadata.description.strip()
        missing = [tag for tag in metadata.hashtags if tag.casefold() not in text.casefold()]
        if missing:
            text = f"{text}\n\n{' '.join(missing)}"
        return text[:5000]
    fallback = (clip.description or clip.hook or clip.transcript or clip.title or "").strip()
    return fallback[:5000]


def _youtube_tags(metadata: UploadMetadata | None) -> list[str]:
    if metadata is None:
        return []
    tags = list(metadata.tags)
    if not tags:
        tags = list(metadata.keywords.primary) + list(metadata.keywords.secondary)
        tags += [tag.lstrip("#") for tag in metadata.hashtags]
    return tags


def _youtube_category(clip: Clip) -> str:
    category = (clip.category or "").strip().lower()
    mapped = CATEGORY_BY_CLIP_CATEGORY.get(category)
    if mapped:
        return mapped
    return settings.youtube_category_default


def default_youtube_metadata(clip: Clip) -> YouTubeMetadata:
    metadata = _clip_metadata(clip)
    title = _youtube_title(metadata, clip)
    return YouTubeMetadata(
        title=title,
        display_title=title,
        description=_youtube_description(metadata, clip),
        tags=_youtube_tags(metadata),
        category_id=_youtube_category(clip),
        privacy_status=settings.youtube_privacy_default,  # type: ignore[arg-type]
        made_for_kids=False,
    )


def _instagram_body(metadata: UploadMetadata | None, clip: Clip) -> str:
    """Keep the human copy, drop a trailing hashtag-only block."""
    if metadata is not None and metadata.description.strip():
        text = metadata.description.strip()
    else:
        text = (clip.description or clip.hook or clip.transcript or clip.title or "").strip()

    lines = [line.rstrip() for line in text.splitlines()]
    while lines and (not lines[-1].strip() or _ONLY_HASHTAGS_RE.match(lines[-1])):
        lines.pop()
    cleaned = "\n".join(lines).strip()
    # Remove inline hashtags so the dedicated hashtag block is the only place
    # they appear; the caption stays readable.
    cleaned = _HASHTAG_TOKEN_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _instagram_display_title(metadata: UploadMetadata | None, clip: Clip) -> str:
    """Reuse the generated title as a history label for Reels.

    Instagram has no separate title field, so the API caption stays untouched
    and this value is only stored with the publish job metadata.
    """

    title = metadata.preferred_title.strip() if metadata is not None else ""
    if not title:
        body = _instagram_body(metadata, clip)
        title = next((line.strip() for line in body.splitlines() if line.strip()), "")
    return " ".join(title.split())[:100] or clip.title or "Untitled clip"


def default_instagram_metadata(clip: Clip) -> InstagramMetadata:
    metadata = _clip_metadata(clip)
    body = _instagram_body(metadata, clip)
    hashtags: list[str] = []
    if metadata is not None:
        hashtags = list(metadata.hashtags)
        if not hashtags:
            hashtags = [normalize_hashtag(tag) for tag in metadata.tags + metadata.keywords.primary]
    hashtags = [tag for tag in clean_hashtags(hashtags) if tag][:MAX_INSTAGRAM_HASHTAGS]

    # Leave room for the hashtag block inside Instagram's 2,200 character cap.
    tag_block = " ".join(hashtags)
    room = MAX_INSTAGRAM_CAPTION - (len(tag_block) + 2 if tag_block else 0)
    if len(body) > room:
        body = body[: max(0, room - 1)].rstrip() + "…"
    caption = f"{body}\n\n{tag_block}".strip() if tag_block else body
    return InstagramMetadata(
        caption=caption[:MAX_INSTAGRAM_CAPTION],
        display_title=_instagram_display_title(metadata, clip),
        hashtags=hashtags,
        mentions=[],
        share_to_feed=settings.instagram_share_to_feed_default,
    )


def build_youtube_payload(metadata: YouTubeMetadata) -> dict:
    return {
        "snippet": {
            "title": metadata.title,
            "description": metadata.description,
            "tags": metadata.tags,
            "categoryId": metadata.category_id,
        },
        "status": {
            "privacyStatus": metadata.privacy_status,
            "selfDeclaredMadeForKids": metadata.made_for_kids,
        },
    }


def build_instagram_caption(metadata: InstagramMetadata) -> str:
    """Fold separate hashtags/mentions into the single caption field Meta accepts."""
    caption = metadata.caption.strip()
    lower = caption.casefold()
    missing_tags = [tag for tag in metadata.hashtags if tag.casefold() not in lower]
    missing_mentions = [mention for mention in metadata.mentions if mention.casefold() not in lower]
    extra: list[str] = []
    if missing_mentions:
        extra.append(" ".join(missing_mentions))
    if missing_tags:
        extra.append(" ".join(missing_tags))
    if extra:
        caption = f"{caption}\n\n{' '.join(extra)}".strip()
    return caption[:MAX_INSTAGRAM_CAPTION]


def build_instagram_container_payload(metadata: InstagramMetadata, media_url: str) -> dict[str, str]:
    return {
        "media_type": "REELS",
        "video_url": media_url,
        "caption": build_instagram_caption(metadata),
        "share_to_feed": "true" if metadata.share_to_feed else "false",
    }


def public_platforms(platforms: list[str], youtube: YouTubeMetadata | None) -> list[str]:
    if "youtube" in platforms and youtube is not None and youtube.privacy_status == "public":
        return ["youtube"]
    return []
