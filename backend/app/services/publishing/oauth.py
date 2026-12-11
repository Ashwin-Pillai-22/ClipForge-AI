"""Google / Instagram OAuth and profile lookups.

Only the official endpoints are used. Tokens are returned to the caller and
never logged; the caller encrypts them before persisting.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import settings
from app.core.logging import get_logger
from app.services.publishing.errors import (
    PlatformNotConfiguredError,
    PublishingError,
    TokenRevokedError,
    redact,
)

logger = get_logger("services.publishing.oauth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"

INSTAGRAM_AUTH_URL = "https://www.instagram.com/oauth/authorize"
INSTAGRAM_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
INSTAGRAM_GRAPH_URL = "https://graph.instagram.com"

# youtube.upload is required to publish. youtube.readonly is the minimum scope
# that allows channels.list to retrieve the channel name and avatar.
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
# Instagram Login for Business/Creator accounts. No Facebook Page is required.
INSTAGRAM_SCOPES = [
    "instagram_business_basic",
    "instagram_business_content_publish",
]


def platform_configured(platform: str) -> bool:
    return settings.youtube_configured if platform == "youtube" else settings.instagram_configured


def missing_platform_settings(platform: str) -> list[str]:
    if platform == "youtube":
        missing = []
        if not settings.youtube_client_id:
            missing.append("YOUTUBE_CLIENT_ID")
        if not settings.youtube_client_secret:
            missing.append("YOUTUBE_CLIENT_SECRET")
        return missing
    missing = []
    if not settings.instagram_app_id:
        missing.append("INSTAGRAM_APP_ID")
    if not settings.instagram_app_secret:
        missing.append("INSTAGRAM_APP_SECRET")
    return missing


def require_platform(platform: str) -> None:
    missing = missing_platform_settings(platform)
    if missing:
        hint = (
            "Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in backend/.env, then restart the backend."
            if platform == "youtube"
            else "Set INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET in backend/.env, then restart the backend."
        )
        raise PlatformNotConfiguredError(platform, missing, hint)


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0))


def _provider_error(platform: str, response: httpx.Response, fallback: str) -> PublishingError:
    message = fallback
    detail: Any = None
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("error_user_msg") or fallback)
            detail = {key: error.get(key) for key in ("type", "code", "error_subcode", "error_user_title")}
        elif isinstance(error, str):
            message = str(payload.get("error_description") or error or fallback)
            detail = payload.get("error_description")
        elif payload.get("error_description"):
            message = str(payload["error_description"])
    return PublishingError(
        message,
        platform=platform,
        retryable=response.status_code >= 500 or response.status_code == 429,
        detail=detail,
        hint="Check the provider app configuration and try connecting again.",
        code="OAUTH_PROVIDER_ERROR",
    )


def youtube_authorize_url(state: str) -> str:
    require_platform("youtube")
    params = {
        "client_id": settings.youtube_client_id,
        "redirect_uri": settings.oauth_callback_url("youtube"),
        "response_type": "code",
        "scope": " ".join(YOUTUBE_SCOPES),
        "access_type": "offline",
        # Force a refresh token even if the user connected before.
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def instagram_authorize_url(state: str) -> str:
    require_platform("instagram")
    params = {
        "client_id": settings.instagram_app_id,
        "redirect_uri": settings.oauth_callback_url("instagram"),
        "response_type": "code",
        "scope": ",".join(INSTAGRAM_SCOPES),
        "state": state,
    }
    return f"{INSTAGRAM_AUTH_URL}?{urlencode(params)}"


def exchange_youtube_code(code: str, redirect_uri: str) -> dict[str, Any]:
    require_platform("youtube")
    data = {
        "code": code,
        "client_id": settings.youtube_client_id,
        "client_secret": settings.youtube_client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    with _client() as client:
        response = client.post(GOOGLE_TOKEN_URL, data=data)
    if response.status_code >= 400:
        raise _provider_error("youtube", response, "Google rejected the authorization code.")
    payload = response.json()
    if not payload.get("access_token"):
        raise PublishingError(
            "Google did not return an access token.",
            platform="youtube",
            retryable=False,
            code="OAUTH_NO_ACCESS_TOKEN",
        )
    return payload


def _is_invalid_grant(response: httpx.Response) -> bool:
    """Detect a revoked/expired refresh token from Google's error payload."""
    try:
        payload = response.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        return False
    error = str(payload.get("error") or "").lower()
    description = str(payload.get("error_description") or "").lower()
    return error == "invalid_grant" or "revoked" in description or "invalid_grant" in description


def refresh_youtube_token(refresh_token: str) -> dict[str, Any]:
    require_platform("youtube")
    data = {
        "refresh_token": refresh_token,
        "client_id": settings.youtube_client_id,
        "client_secret": settings.youtube_client_secret,
        "grant_type": "refresh_token",
    }
    try:
        with _client() as client:
            response = client.post(GOOGLE_TOKEN_URL, data=data)
    except httpx.HTTPError as exc:
        raise PublishingError(
            "Could not reach Google to refresh the YouTube token.",
            platform="youtube",
            retryable=True,
            detail=redact(exc),
            hint="Check the network connection. ClipForge retries automatically.",
            code="YOUTUBE_NETWORK_ERROR",
            category="network",
        ) from exc
    if response.status_code >= 400:
        if _is_invalid_grant(response):
            # The user revoked access (or the refresh token expired). Retrying
            # cannot fix this; only reconnecting the account can.
            raise TokenRevokedError("youtube")
        raise _provider_error("youtube", response, "Google rejected the refresh token.")
    return response.json()


def fetch_youtube_channel(access_token: str) -> dict[str, Any]:
    with _client() as client:
        response = client.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "snippet,statistics", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code == 401:
        from app.services.publishing.errors import TokenExpiredError

        raise TokenExpiredError("youtube")
    if response.status_code >= 400:
        raise _provider_error("youtube", response, "Could not read the YouTube channel.")
    items = response.json().get("items") or []
    if not items:
        raise PublishingError(
            "This Google account has no YouTube channel.",
            platform="youtube",
            retryable=False,
            hint="Create a YouTube channel for this Google account, then connect again.",
            code="YOUTUBE_CHANNEL_MISSING",
        )
    item = items[0]
    snippet = item.get("snippet") or {}
    thumbnails = snippet.get("thumbnails") or {}
    avatar = (
        (thumbnails.get("high") or {}).get("url")
        or (thumbnails.get("medium") or {}).get("url")
        or (thumbnails.get("default") or {}).get("url")
    )
    return {
        "platform_user_id": str(item.get("id") or ""),
        "username": str(snippet.get("title") or ""),
        "display_name": str(snippet.get("title") or ""),
        "avatar_url": avatar,
        "metadata": {"statistics": item.get("statistics") or {}},
    }


def revoke_google_token(token: str) -> None:
    if not token:
        return
    try:
        with _client() as client:
            client.post(GOOGLE_REVOKE_URL, data={"token": token})
    except Exception as exc:  # best effort: disconnecting locally still works
        logger.warning("Google token revoke failed: %s", redact(exc))


def exchange_instagram_code(code: str, redirect_uri: str) -> dict[str, Any]:
    require_platform("instagram")
    data = {
        "client_id": settings.instagram_app_id,
        "client_secret": settings.instagram_app_secret,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
        "code": code,
    }
    with _client() as client:
        response = client.post(INSTAGRAM_TOKEN_URL, data=data)
    if response.status_code >= 400:
        raise _provider_error("instagram", response, "Instagram rejected the authorization code.")
    short = response.json()
    short_token = short.get("access_token")
    if not short_token:
        raise PublishingError(
            "Instagram did not return an access token.",
            platform="instagram",
            retryable=False,
            code="OAUTH_NO_ACCESS_TOKEN",
        )

    # Exchange the short-lived token for a 60-day long-lived token. This is the
    # token that can be refreshed without another login.
    try:
        with _client() as client:
            long_response = client.get(
                f"{INSTAGRAM_GRAPH_URL}/access_token",
                params={
                    "grant_type": "ig_exchange_token",
                    "client_secret": settings.instagram_app_secret,
                    "access_token": short_token,
                },
            )
        if long_response.status_code < 400:
            long = long_response.json()
            if long.get("access_token"):
                short.update(long)
                short["short_lived_token"] = short_token
    except Exception as exc:  # keep the short-lived token if exchange is unavailable
        logger.warning("Instagram long-lived token exchange failed: %s", redact(exc))

    short.setdefault("user_id", str(short.get("user_id") or ""))
    return short


def fetch_instagram_profile(access_token: str) -> dict[str, Any]:
    with _client() as client:
        response = client.get(
            f"{INSTAGRAM_GRAPH_URL}/{settings.instagram_graph_version}/me",
            params={
                "fields": "id,user_id,username,account_type,profile_picture_url",
                "access_token": access_token,
            },
        )
    if response.status_code == 401:
        from app.services.publishing.errors import TokenExpiredError

        raise TokenExpiredError("instagram")
    if response.status_code >= 400:
        raise _provider_error("instagram", response, "Could not read the Instagram profile.")
    payload = response.json()
    user_id = str(payload.get("user_id") or payload.get("id") or "")
    username = str(payload.get("username") or "")
    if not user_id or not username:
        raise PublishingError(
            "Instagram did not return a professional account.",
            platform="instagram",
            retryable=False,
            hint="Use an Instagram Creator or Business account. Personal accounts cannot publish through the API.",
            code="INSTAGRAM_PROFILE_INVALID",
        )
    return {
        "platform_user_id": user_id,
        "username": username,
        "display_name": username,
        "avatar_url": payload.get("profile_picture_url"),
        "metadata": {"account_type": payload.get("account_type")},
    }


def refresh_instagram_token(access_token: str) -> dict[str, Any]:
    with _client() as client:
        response = client.get(
            f"{INSTAGRAM_GRAPH_URL}/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": access_token},
        )
    if response.status_code >= 400:
        raise _provider_error("instagram", response, "Instagram rejected the refresh token.")
    payload = response.json()
    if not payload.get("access_token"):
        raise PublishingError(
            "Instagram did not return a refreshed token.",
            platform="instagram",
            retryable=False,
            hint="Disconnect and reconnect the Instagram account.",
            code="TOKEN_REFRESH_FAILED",
        )
    return payload
