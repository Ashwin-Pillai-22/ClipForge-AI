"""Connected-account API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SocialPlatform = Literal["youtube", "instagram"]


class AccountOut(BaseModel):
    platform: SocialPlatform
    connected: bool = False
    configured: bool = False
    username: str | None = None
    display_name: str | None = None
    avatar_url: str | None = None
    platform_user_id: str | None = None
    account_type: str | None = None
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    expires_in_sec: int | None = None
    connected_at: datetime | None = None
    status: str | None = None
    last_error: str | None = None
    setup_hint: str = ""
    required_scopes: list[str] = Field(default_factory=list)


class AccountsOut(BaseModel):
    items: list[AccountOut]
    public_base_url: str = ""
    public_base_url_configured: bool = False
    instagram_media_ready: bool = False
    frontend_base_url: str = ""


class ConnectRequest(BaseModel):
    return_path: str = Field(default="/settings", max_length=300)


class ConnectOut(BaseModel):
    platform: SocialPlatform
    authorize_url: str | None = None
    configured: bool
    message: str


class DisconnectOut(BaseModel):
    platform: SocialPlatform
    message: str
