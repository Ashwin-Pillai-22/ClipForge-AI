"""Path, filename and URL safety helpers."""

from __future__ import annotations

import ipaddress
import re
import socket
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

from app.config import settings
from app.core.exceptions import ValidationError

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def sanitize_filename(name: str, fallback: str = "video.mp4") -> str:
    """Strip directories, unicode tricks and dangerous characters."""
    name = unicodedata.normalize("NFKC", name or "")
    name = name.replace("\\", "/").split("/")[-1].strip()
    name = _SAFE_NAME_RE.sub("_", name)
    name = name.strip("._")
    if not name:
        name = fallback
    if len(name) > 160:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:150] + dot + ext) if dot else name[:160]
    return name


def safe_extension(filename: str) -> str:
    return Path(filename).suffix.lower()


def validate_upload_filename(filename: str) -> str:
    clean = sanitize_filename(filename)
    ext = safe_extension(clean)
    if ext not in settings.extension_set:
        raise ValidationError(
            f"Unsupported file type '{ext or 'unknown'}'.",
            hint="Supported formats: " + ", ".join(sorted(settings.extension_set)),
            code="UNSUPPORTED_FORMAT",
        )
    return clean


def ensure_within_storage(path: Path | str) -> Path:
    """Resolve a path and guarantee it is inside the storage root."""
    root = settings.storage_path.resolve()
    resolved = Path(path).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValidationError(
            "Resolved path escapes the storage root.",
            hint="This is a safety check; the request was rejected.",
            status_code=400,
            code="PATH_TRAVERSAL",
        ) from exc
    return resolved


def safe_child(directory: Path, name: str) -> Path:
    """Join a sanitized child name to a directory and verify containment."""
    if "/" in name or "\\" in name or name in {"", ".", ".."}:
        raise ValidationError("Invalid file name.", code="INVALID_FILENAME")
    candidate = (directory / name).resolve()
    ensure_within_storage(candidate)
    return candidate


def validate_video_id(video_id: str) -> str:
    if not _VIDEO_ID_RE.match(video_id or ""):
        raise ValidationError("Invalid video id.", code="INVALID_VIDEO_ID")
    return video_id


def _is_public_ip(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        raw = info[4][0]
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return False
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            return False
    return True


def validate_source_url(url: str) -> str:
    """Validate a user supplied video URL (SSRF guard)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError(
            "Only http(s) URLs are supported.",
            hint="Paste a public video page URL such as a YouTube link you own or are authorized to process.",
            code="INVALID_URL",
        )
    if not parsed.hostname:
        raise ValidationError("URL has no host.", code="INVALID_URL")
    if parsed.hostname in {"localhost", "localhost.localdomain"}:
        raise ValidationError(
            "Local addresses are not allowed.",
            hint="Use a public video URL.",
            code="URL_NOT_ALLOWED",
        )
    try:
        ip = ipaddress.ip_address(parsed.hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValidationError(
                "Private network addresses are not allowed.",
                code="URL_NOT_ALLOWED",
            )
    except ValueError:
        # Hostname: resolve and make sure it is public.
        if not _is_public_ip(parsed.hostname):
            raise ValidationError(
                "Could not verify that this host is public.",
                hint="Check the URL, or download the video and upload the file instead.",
                code="URL_NOT_ALLOWED",
            )
    return parsed.geturl()


def human_bytes(num: int | float | None) -> str:
    if not num:
        return "0 B"
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"
