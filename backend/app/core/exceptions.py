"""Domain exceptions and FastAPI exception handlers.

Every error carries a stable machine code, a human message, optional detail and
an actionable hint. The frontend renders the hint instead of a bare 500.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class AppError(Exception):
    status_code = 400
    code = "APP_ERROR"

    def __init__(
        self,
        message: str,
        *,
        detail: Any = None,
        hint: str | None = None,
        status_code: int | None = None,
        code: str | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.hint = hint
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "detail": self.detail,
                "hint": self.hint,
            }
        }


class NotFoundError(AppError):
    status_code = 404
    code = "NOT_FOUND"


class ValidationError(AppError):
    status_code = 422
    code = "VALIDATION_ERROR"


class ConflictError(AppError):
    status_code = 409
    code = "CONFLICT"


class UnsupportedMediaError(AppError):
    status_code = 415
    code = "UNSUPPORTED_MEDIA"


class MediaUnreadableError(AppError):
    status_code = 422
    code = "MEDIA_UNREADABLE"


class NoAudioError(AppError):
    status_code = 422
    code = "NO_AUDIO"


class TranscriptionError(AppError):
    status_code = 500
    code = "TRANSCRIPTION_FAILED"


class LLMError(AppError):
    status_code = 503
    code = "LLM_UNAVAILABLE"


class RenderError(AppError):
    status_code = 500
    code = "RENDER_FAILED"


class DiskSpaceError(AppError):
    status_code = 507
    code = "INSUFFICIENT_STORAGE"


class CancelledError(AppError):
    status_code = 409
    code = "CANCELLED"


def register_exception_handlers(app: FastAPI) -> None:
    from app.core.logging import get_logger

    logger = get_logger("app.errors")

    @app.exception_handler(AppError)
    async def _app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("%s: %s", exc.code, exc.message)
        else:
            logger.warning("%s: %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


    @app.exception_handler(Exception)
    async def _unhandled_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An unexpected error occurred.",
                    "detail": str(exc),
                    "hint": "Check the backend logs for the full traceback.",
                }
            },
        )
