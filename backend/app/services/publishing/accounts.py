"""Connected account persistence, OAuth state and token lifecycle.

Tokens never leave this module in plaintext except as an outbound Authorization
header. Everything persisted is encrypted by :mod:`app.core.secrets`.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.secrets import decrypt_token, encrypt_token
from app.db.models import OAuthState, SocialAccount, utcnow
from app.schemas.accounts import AccountOut, SocialPlatform
from app.services.publishing import oauth
from app.services.publishing.errors import PublishingError, TokenExpiredError, redact

logger = get_logger("services.publishing.accounts")

PLATFORM_LABELS: dict[str, str] = {"youtube": "YouTube", "instagram": "Instagram"}
VALID_PLATFORMS = ("youtube", "instagram")
REFRESH_MARGIN_SEC = 300
CONNECTED_STATES = ("CONNECTED", "EXPIRED")

_REFRESH_LOCK = threading.Lock()
_REFRESH_LOCKS: dict[str, threading.Lock] = {}


def _aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; compare everything in UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _state_hash(state: str) -> str:
    return hashlib.sha256(f"oauth-state-v1|{state}".encode("utf-8")).hexdigest()


def _safe_return_path(value: str | None) -> str:
    """Only allow same-origin relative paths for the post-OAuth redirect."""
    path = (value or "/settings").strip()
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/settings"
    return path[:300]


def _lock_for(account_id: str) -> threading.Lock:
    with _REFRESH_LOCK:
        lock = _REFRESH_LOCKS.get(account_id)
        if lock is None:
            lock = threading.Lock()
            _REFRESH_LOCKS[account_id] = lock
        return lock


def require_platform(platform: str) -> None:
    if platform not in VALID_PLATFORMS:
        raise ValidationError(f"Unknown platform: {platform}", code="UNKNOWN_PLATFORM")
    oauth.require_platform(platform)


# ---------------------------------------------------------------------------
# OAuth state
# ---------------------------------------------------------------------------


def create_oauth_state(db: Session, platform: str, return_path: str | None = "/settings") -> str:
    """Create a single-use CSRF state and return the raw value for the URL.

    Only the hash is stored, so a database leak cannot be replayed as a valid
    state. Old rows are pruned opportunistically.
    """
    now = utcnow()
    db.query(OAuthState).filter(OAuthState.expires_at < now - timedelta(hours=1)).delete(
        synchronize_session=False
    )
    raw = secrets.token_urlsafe(32)
    row = OAuthState(
        platform=platform,
        state_hash=_state_hash(raw),
        redirect_uri=settings.oauth_callback_url(platform),
        return_path=_safe_return_path(return_path),
        created_at=now,
        expires_at=now + timedelta(seconds=settings.oauth_state_ttl_sec),
    )
    db.add(row)
    db.commit()
    return raw


def consume_oauth_state(db: Session, platform: str, state: str | None) -> OAuthState:
    """Validate and burn a state. Any failure is a hard 422."""
    if not state:
        raise ValidationError(
            "The authorization response is missing its state parameter.",
            hint="Start the connection again from Settings.",
            code="OAUTH_STATE_MISSING",
        )
    row = db.execute(
        select(OAuthState).where(
            OAuthState.state_hash == _state_hash(state), OAuthState.platform == platform
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValidationError(
            "This authorization link is not valid for this server.",
            hint="Start the connection again from Settings. Do not reuse a callback URL.",
            code="OAUTH_STATE_INVALID",
        )
    if row.used_at is not None:
        raise ValidationError(
            "This authorization link was already used.",
            hint="Start the connection again from Settings.",
            code="OAUTH_STATE_USED",
        )
    expires_at = _aware(row.expires_at)
    if expires_at is None or expires_at < utcnow():
        raise ValidationError(
            "This authorization link has expired.",
            hint="Start the connection again from Settings.",
            code="OAUTH_STATE_EXPIRED",
        )
    row.used_at = utcnow()
    db.commit()
    return row


# ---------------------------------------------------------------------------
# Account reads
# ---------------------------------------------------------------------------


def get_account(db: Session, platform: str) -> SocialAccount | None:
    return db.execute(
        select(SocialAccount).where(SocialAccount.platform == platform)
    ).scalar_one_or_none()


def require_account(db: Session, platform: str) -> SocialAccount:
    account = get_account(db, platform)
    if account is None or not account.access_token_enc:
        raise ValidationError(
            f"Connect a {PLATFORM_LABELS.get(platform, platform)} account before publishing.",
            hint="Open Settings → Connected accounts and connect the platform.",
            code="ACCOUNT_NOT_CONNECTED",
        )
    return account


def account_label(account: SocialAccount) -> str:
    name = account.display_name or account.username or account.platform_user_id
    platform = PLATFORM_LABELS.get(account.platform, account.platform.title())
    return f"{platform} · {name}" if name else platform


def account_to_out(account: SocialAccount | None, platform: str) -> AccountOut:
    configured = oauth.platform_configured(platform)
    required = oauth.YOUTUBE_SCOPES if platform == "youtube" else oauth.INSTAGRAM_SCOPES
    setup_hint = ""

    if not configured:
        missing = oauth.missing_platform_settings(platform)
        setup_hint = (
            f"Backend not configured. Set {', '.join(missing)} in backend/.env and restart."
        )
    elif platform == "instagram" and not settings.instagram_media_ready:
        setup_hint = (
            "Set PUBLIC_BASE_URL to a public HTTPS origin (tunnel or deployed domain) so "
            "Instagram can download rendered clips."
        )

    if account is None:
        if not setup_hint:
            setup_hint = (
                "Sign in with the Google account that owns the YouTube channel."
                if platform == "youtube"
                else "Connect an Instagram Creator or Business account. Personal accounts cannot publish via the API."
            )
        return AccountOut(
            platform=platform,  # type: ignore[arg-type]
            connected=False,
            configured=configured,
            setup_hint=setup_hint,
            required_scopes=list(required),
        )

    expires_at = _aware(account.expires_at)
    expires_in = None
    if expires_at is not None:
        expires_in = max(0, int((expires_at - utcnow()).total_seconds()))

    scopes = [part for part in (account.scopes or "").replace(",", " ").split() if part]
    metadata = dict(account.metadata_json or {})
    connected = bool(account.access_token_enc) and account.status in CONNECTED_STATES
    if not setup_hint:
        if platform == "instagram" and not settings.instagram_media_ready:
            setup_hint = (
                "Instagram can publish only when PUBLIC_BASE_URL points at a public HTTPS origin."
            )
        elif account.status == "EXPIRED":
            setup_hint = "The token expired. ClipForge refreshes it automatically; if publishing fails, reconnect."

    return AccountOut(
        platform=platform,  # type: ignore[arg-type]
        connected=connected,
        configured=configured,
        username=account.username or None,
        display_name=account.display_name or account.username or None,
        avatar_url=account.avatar_url,
        platform_user_id=account.platform_user_id or None,
        account_type=metadata.get("account_type"),
        scopes=scopes,
        expires_at=expires_at,
        expires_in_sec=expires_in,
        connected_at=_aware(account.connected_at),
        status=account.status,
        last_error=account.last_error,
        setup_hint=setup_hint,
        required_scopes=list(required),
    )


# ---------------------------------------------------------------------------
# Account writes
# ---------------------------------------------------------------------------


def _token_expiry(payload: dict[str, Any]) -> datetime | None:
    raw = payload.get("expires_in")
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return utcnow() + timedelta(seconds=seconds)


def upsert_account(
    db: Session,
    platform: str,
    *,
    profile: dict[str, Any],
    token: dict[str, Any],
) -> SocialAccount:
    """Persist a successful OAuth connection, replacing prior credentials."""
    access_token = str(token.get("access_token") or "")
    if not access_token:
        raise PublishingError(
            "The provider did not return an access token.",
            platform=platform,
            retryable=False,
            code="OAUTH_NO_ACCESS_TOKEN",
        )

    account = get_account(db, platform)
    if account is None:
        account = SocialAccount(platform=platform)
        db.add(account)

    account.platform_user_id = str(profile.get("platform_user_id") or "")
    account.username = str(profile.get("username") or "")
    account.display_name = profile.get("display_name")
    account.avatar_url = profile.get("avatar_url")
    account.access_token_enc = encrypt_token(access_token)
    refresh_token = token.get("refresh_token")
    if refresh_token:
        account.refresh_token_enc = encrypt_token(str(refresh_token))
    account.token_type = str(token.get("token_type") or "Bearer")
    scope_value = token.get("scope") or token.get("scopes") or ""
    if isinstance(scope_value, (list, tuple)):
        scope_value = " ".join(str(part) for part in scope_value)
    account.scopes = str(scope_value or "")
    account.expires_at = _token_expiry(token)
    account.status = "CONNECTED"
    account.last_error = None
    account.connected_at = utcnow()
    account.metadata_json = dict(profile.get("metadata") or {})
    db.commit()
    db.refresh(account)
    logger.info("Connected %s account %s", platform, account.username or account.platform_user_id)
    return account


def disconnect_account(db: Session, platform: str) -> bool:
    account = get_account(db, platform)
    if account is None:
        return False
    if platform == "youtube" and account.refresh_token_enc:
        try:
            oauth.revoke_google_token(decrypt_token(account.refresh_token_enc))
        except Exception as exc:  # best effort; local disconnect still succeeds
            logger.warning("Could not revoke YouTube token: %s", redact(exc))
    db.delete(account)
    db.commit()
    logger.info("Disconnected %s account", platform)
    return True


def mark_account_error(db: Session, account: SocialAccount, message: str, *, expired: bool = False) -> None:
    account.status = "EXPIRED" if expired else "ERROR"
    account.last_error = redact(message, 500)
    db.commit()


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


def _expiring(account: SocialAccount) -> bool:
    expires_at = _aware(account.expires_at)
    if expires_at is None:
        return False
    return expires_at <= utcnow() + timedelta(seconds=REFRESH_MARGIN_SEC)


def refresh_account_token(db: Session, account: SocialAccount, *, force: bool = True) -> str:
    """Refresh and persist the access token.

    A per-account lock keeps concurrent publish jobs from racing on the same
    refresh token, which some providers rotate on every use.
    """
    with _lock_for(account.id):
        # Another thread may have refreshed while we waited for the lock.
        db.refresh(account)
        if not force and not _expiring(account):
            return decrypt_token(account.access_token_enc)

        platform = account.platform
        refresh_token = decrypt_token(account.refresh_token_enc) if account.refresh_token_enc else ""
        try:
            if platform == "youtube":
                if not refresh_token:
                    raise TokenExpiredError(
                        platform,
                        "YouTube did not grant a refresh token. Reconnect the channel.",
                    )
                payload = oauth.refresh_youtube_token(refresh_token)
            else:
                # Instagram long-lived tokens refresh themselves; there is no
                # separate refresh token for Instagram Login.
                current = decrypt_token(account.access_token_enc)
                if not current:
                    raise TokenExpiredError(platform)
                payload = oauth.refresh_instagram_token(current)

            access = str(payload.get("access_token") or "")
            if not access:
                raise TokenExpiredError(platform)
            account.access_token_enc = encrypt_token(access)
            if payload.get("refresh_token"):
                account.refresh_token_enc = encrypt_token(str(payload["refresh_token"]))
            account.expires_at = _token_expiry(payload) or account.expires_at
            account.status = "CONNECTED"
            account.last_error = None
            db.commit()
            logger.info("Refreshed %s access token", platform)
            return access
        except PublishingError as exc:
            account.status = "EXPIRED"
            account.last_error = redact(exc.message, 500)
            db.commit()
            raise


def access_token_for(db: Session, account: SocialAccount, *, force_refresh: bool = False) -> str:
    """Return a usable access token, refreshing proactively when near expiry."""
    token = decrypt_token(account.access_token_enc)
    if not token:
        raise TokenExpiredError(account.platform, "The stored access token is empty.")
    if force_refresh or _expiring(account):
        return refresh_account_token(db, account, force=force_refresh)
    return token


def ensure_connected(platform: str) -> None:
    """Raise the same actionable error the UI shows when a platform is absent."""
    if platform not in VALID_PLATFORMS:
        raise NotFoundError(f"Unknown platform: {platform}", code="UNKNOWN_PLATFORM")
    oauth.require_platform(platform)
