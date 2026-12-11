"""Connected account OAuth endpoints.

The browser is redirected to the provider, then back to this backend. The
callback always ends in a redirect to the frontend settings page, never in a
JSON response containing credentials.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.config import settings
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import get_logger
from app.schemas.accounts import AccountsOut, ConnectOut, ConnectRequest, DisconnectOut
from app.services.publishing import accounts, oauth

logger = get_logger("api.accounts")

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

PLATFORM_LABELS = {"youtube": "YouTube", "instagram": "Instagram"}


def _ensure_platform(platform: str) -> str:
    if platform not in accounts.VALID_PLATFORMS:
        raise NotFoundError(f"Unknown platform: {platform}", code="UNKNOWN_PLATFORM")
    return platform


def _frontend_redirect(path: str, **params: str) -> RedirectResponse:
    base = settings.frontend_base_url or "http://localhost:5173"
    target = f"{base}{path}"
    if params:
        target = f"{target}{'&' if '?' in target else '?'}{urlencode(params)}"
    return RedirectResponse(target, status_code=302)


def _callback_redirect(return_path: str, **params: str) -> RedirectResponse:
    return _frontend_redirect(return_path or "/settings", **params)


@router.get("", response_model=AccountsOut)
def list_accounts(db: Session = Depends(get_db)) -> AccountsOut:
    return AccountsOut(
        items=[
            accounts.account_to_out(accounts.get_account(db, "youtube"), "youtube"),
            accounts.account_to_out(accounts.get_account(db, "instagram"), "instagram"),
        ],
        public_base_url=settings.public_base_url,
        public_base_url_configured=bool(settings.public_base_url),
        instagram_media_ready=settings.instagram_media_ready,
        frontend_base_url=settings.frontend_base_url,
    )


@router.post("/{platform}/connect", response_model=ConnectOut)
def connect(platform: str, payload: ConnectRequest, db: Session = Depends(get_db)) -> ConnectOut:
    _ensure_platform(platform)
    oauth.require_platform(platform)
    state = accounts.create_oauth_state(db, platform, payload.return_path)
    authorize_url = (
        oauth.youtube_authorize_url(state)
        if platform == "youtube"
        else oauth.instagram_authorize_url(state)
    )
    return ConnectOut(
        platform=platform,  # type: ignore[arg-type]
        authorize_url=authorize_url,
        configured=True,
        message=f"Redirecting to {PLATFORM_LABELS[platform]}…",
    )


@router.get("/{platform}/callback")
def callback(
    platform: str,
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    _ensure_platform(platform)
    try:
        state_row = accounts.consume_oauth_state(db, platform, state)
    except AppError as exc:
        logger.warning("Rejected %s OAuth callback: %s", platform, exc.code)
        return _callback_redirect(
            "/settings",
            connect="error",
            platform=platform,
            code=exc.code,
            message=exc.message,
        )

    return_path = state_row.return_path or "/settings"

    if error:
        message = error_description or f"{PLATFORM_LABELS[platform]} denied the authorization request."
        logger.warning("%s OAuth denied: %s", platform, error)
        return _callback_redirect(
            return_path,
            connect="error",
            platform=platform,
            code="OAUTH_DENIED",
            message=message[:300],
        )
    if not code:
        return _callback_redirect(
            return_path,
            connect="error",
            platform=platform,
            code="OAUTH_CODE_MISSING",
            message="The provider did not return an authorization code.",
        )

    try:
        if platform == "youtube":
            token = oauth.exchange_youtube_code(code, state_row.redirect_uri)
            profile = oauth.fetch_youtube_channel(str(token.get("access_token") or ""))
        else:
            token = oauth.exchange_instagram_code(code, state_row.redirect_uri)
            profile = oauth.fetch_instagram_profile(str(token.get("access_token") or ""))
        account = accounts.upsert_account(db, platform, profile=profile, token=token)
    except AppError as exc:
        logger.warning("%s OAuth exchange failed: %s (%s)", platform, exc.message, exc.code)
        return _callback_redirect(
            return_path,
            connect="error",
            platform=platform,
            code=exc.code,
            message=exc.message[:300],
        )
    except Exception:
        logger.exception("Unexpected %s OAuth exchange failure", platform)
        return _callback_redirect(
            return_path,
            connect="error",
            platform=platform,
            code="OAUTH_EXCHANGE_FAILED",
            message="The provider connection failed. Check the backend logs and try again.",
        )

    logger.info("Connected %s account via OAuth", platform)
    return _callback_redirect(
        return_path,
        connect="success",
        platform=platform,
        account=account.username or account.platform_user_id or "",
    )


@router.post("/{platform}/disconnect", response_model=DisconnectOut)
def disconnect(platform: str, db: Session = Depends(get_db)) -> DisconnectOut:
    _ensure_platform(platform)
    removed = accounts.disconnect_account(db, platform)
    return DisconnectOut(
        platform=platform,  # type: ignore[arg-type]
        message=(
            f"Disconnected {PLATFORM_LABELS[platform]}."
            if removed
            else f"No {PLATFORM_LABELS[platform]} account was connected."
        ),
    )


@router.post("/{platform}/refresh", response_model=ConnectOut)
def refresh(platform: str, db: Session = Depends(get_db)) -> ConnectOut:
    _ensure_platform(platform)
    account = accounts.require_account(db, platform)
    accounts.refresh_account_token(db, account, force=True)
    return ConnectOut(
        platform=platform,  # type: ignore[arg-type]
        configured=oauth.platform_configured(platform),
        message=f"{PLATFORM_LABELS[platform]} token refreshed.",
    )
