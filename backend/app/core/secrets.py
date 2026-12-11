"""Token encryption and signed media URLs.

OAuth access/refresh tokens are encrypted with Fernet before they touch the
database. The key is derived from ``TOKEN_ENCRYPTION_KEY`` or
``APP_SECRET_KEY``. When neither is configured, a random secret is generated
once and persisted under ``STORAGE_ROOT`` so tokens survive restarts without
requiring any setup.

Signed media URLs are intentionally separate from the encryption key: they are
short-lived, HMAC-protected grants that let Meta fetch one rendered clip over
HTTPS. The payload is not secret (it contains a clip/job id and expiry), but it
cannot be forged or extended.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.core.exceptions import ValidationError
from app.core.logging import get_logger

logger = get_logger("core.secrets")

_ENCRYPTION_PREFIX = "fernet:v1:"
_KEY_LOCK = threading.Lock()
_FERNET: Fernet | None = None
_PERSISTED_SECRET: str | None = None


def _read_persisted_secret() -> str:
    global _PERSISTED_SECRET
    if _PERSISTED_SECRET:
        return _PERSISTED_SECRET
    path: Path = settings.secrets_path
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            _PERSISTED_SECRET = value
            return value

    value = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(value, encoding="utf-8")
    try:
        os.chmod(temp, 0o600)
    except OSError:  # pragma: no cover - Windows ACLs differ
        pass
    os.replace(temp, path)
    logger.info("Generated a persistent application secret at %s", path)
    _PERSISTED_SECRET = value
    return value


def _secret_material() -> str:
    return settings.app_secret_key or _read_persisted_secret()


def _fernet() -> Fernet:
    global _FERNET
    if _FERNET is not None:
        return _FERNET
    with _KEY_LOCK:
        if _FERNET is not None:
            return _FERNET
        explicit = settings.token_encryption_key.strip()
        if explicit:
            try:
                key = explicit.encode("ascii")
                Fernet(key)  # validate eagerly so a bad env var fails loudly
            except Exception:
                key = base64.urlsafe_b64encode(hashlib.sha256(explicit.encode("utf-8")).digest())
        else:
            key = base64.urlsafe_b64encode(hashlib.sha256(_secret_material().encode("utf-8")).digest())
        _FERNET = Fernet(key)
        return _FERNET


def encrypt_token(value: str | None) -> str:
    """Encrypt a token for storage. Empty values stay empty."""
    if not value:
        return ""
    return _ENCRYPTION_PREFIX + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_token(value: str | None) -> str:
    """Decrypt a stored token. Raises a domain error on tampering."""
    if not value:
        return ""
    if not value.startswith(_ENCRYPTION_PREFIX):
        raise ValidationError(
            "A stored credential is in an unsupported format.",
            hint="Disconnect and reconnect the affected account.",
            code="TOKEN_DECRYPT_FAILED",
        )
    try:
        return _fernet().decrypt(value[len(_ENCRYPTION_PREFIX) :].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise ValidationError(
            "A stored credential could not be decrypted.",
            hint="Disconnect and reconnect the affected account. If you changed APP_SECRET_KEY, reconnect all accounts.",
            code="TOKEN_DECRYPT_FAILED",
        ) from exc


def _signing_secret() -> bytes:
    material = f"media-token-v1|{_secret_material()}"
    return hashlib.sha256(material.encode("utf-8")).digest()


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(f"{value}{padding}")


def sign_media_token(payload: dict[str, Any], *, ttl_sec: int | None = None) -> str:
    """Create a compact, expiring HMAC grant for one media file."""
    now = int(time.time())
    body = dict(payload)
    body["iat"] = now
    body["exp"] = now + int(ttl_sec if ttl_sec is not None else settings.media_url_ttl_sec)
    encoded = _b64encode(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _b64encode(hmac.new(_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest())
    return f"{encoded}.{signature}"


def verify_media_token(token: str) -> dict[str, Any]:
    """Validate a signed media grant and return its payload."""
    try:
        encoded, signature = token.split(".", 1)
    except ValueError as exc:
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID") from exc
    expected = _b64encode(hmac.new(_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID")
    try:
        payload = json.loads(_b64decode(encoded))
    except Exception as exc:  # noqa: BLE001 - malformed payload is a client error
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID") from exc
    if not isinstance(payload, dict) or "exp" not in payload:
        raise ValidationError("This media link is invalid.", code="MEDIA_TOKEN_INVALID")
    if int(payload["exp"]) < int(time.time()):
        raise ValidationError(
            "This media link has expired.",
            hint="Start the publish again to generate a fresh link.",
            code="MEDIA_TOKEN_EXPIRED",
        )
    return payload
