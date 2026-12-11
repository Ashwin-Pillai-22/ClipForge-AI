"""Domain errors for publishing integrations.

Provider responses can contain request URLs with access tokens. Every message
that reaches a log or the database passes through :func:`redact` first.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.exceptions import AppError

_SECRET_QUERY_RE = re.compile(
    r"(access_token|refresh_token|client_secret|client_id|code|state|id_token)=([^&\s\"']+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


def redact(value: Any, limit: int = 1200) -> str:
    text = str(value or "")
    text = _SECRET_QUERY_RE.sub(r"\1=<redacted>", text)
    text = _BEARER_RE.sub(r"\1<redacted>", text)
    return text[:limit]


class PublishingError(AppError):
    status_code = 502
    code = "PUBLISHING_FAILED"

    def __init__(
        self,
        message: str,
        *,
        platform: str | None = None,
        retryable: bool = True,
        hint: str | None = None,
        detail: Any = None,
        code: str | None = None,
        status_code: int | None = None,
        uncertain: bool = False,
        retry_after: float | None = None,
        http_status: int | None = None,
        category: str | None = None,
    ):
        super().__init__(
            redact(message, 2000),
            detail=redact(detail, 2000) if detail else None,
            hint=hint,
            code=code,
            status_code=status_code,
        )
        self.platform = platform
        self.retryable = retryable
        # Set when a provider may have accepted a publish request but the
        # response was lost. Retrying blindly could create a duplicate post.
        self.uncertain = uncertain
        # Server-supplied cool-down (``Retry-After``) in seconds, if any.
        self.retry_after = retry_after
        # HTTP status and a coarse category used for structured job logs.
        self.http_status = http_status
        self.category = category


class TokenExpiredError(PublishingError):
    code = "TOKEN_EXPIRED"

    def __init__(self, platform: str, message: str = "The access token has expired."):
        super().__init__(
            message,
            platform=platform,
            retryable=False,
            hint="ClipForge will refresh the token automatically. If this repeats, reconnect the account.",
            code="TOKEN_EXPIRED",
            category="auth",
        )


class TokenRevokedError(PublishingError):
    """The user revoked access or the refresh token is no longer valid.

    This cannot be fixed by retrying: the user must reconnect the account.
    """

    def __init__(self, platform: str):
        super().__init__(
            f"{platform.title()} authorization was revoked or is no longer valid.",
            platform=platform,
            retryable=False,
            hint=(
                f"Reconnect your {platform.title()} account in Settings → Connected accounts, "
                "then publish again."
            ),
            code="YOUTUBE_AUTH_ERROR" if platform == "youtube" else "INSTAGRAM_AUTH_ERROR",
            category="auth",
        )


class PlatformNotConfiguredError(PublishingError):
    status_code = 503
    code = "PLATFORM_NOT_CONFIGURED"

    def __init__(self, platform: str, missing: list[str], hint: str):
        super().__init__(
            f"{platform.title()} is not configured on this backend.",
            platform=platform,
            retryable=False,
            detail={"missing": missing},
            hint=hint,
            code="PLATFORM_NOT_CONFIGURED",
        )
