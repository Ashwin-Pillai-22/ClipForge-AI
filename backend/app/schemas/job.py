"""Pydantic schemas — jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    kind: str
    status: str
    stage: str
    progress: float
    message: str
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    logs: list[dict[str, Any]] = []
    payload_json: dict[str, Any] = {}
    attempts: int = 0
    cancel_requested: bool = False
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobListOut(BaseModel):
    items: list[JobOut]
    total: int


class JobCreateResponse(BaseModel):
    job: JobOut
    message: str
