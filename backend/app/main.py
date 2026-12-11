"""ClipForge AI — FastAPI application entry point."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import accounts, auto_edit, auto_process, clips, exports, facecam, jobs, live, projects, publishing, system
from app.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.db.session import engine, init_db
from app.services.auto_process import start_auto_process, stop_auto_process
from app.services.live.manager import manager as live_manager
from app.services.metadata_generator import recover_interrupted_metadata
from app.services.publishing.service import start_publishing, stop_publishing
from app.workers.runtime import start_queue, stop_queue

configure_logging()
logger = get_logger("app.main")

VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting ClipForge AI backend (env=%s)", settings.env)
    settings.ensure_directories()
    init_db()
    interrupted = recover_interrupted_metadata()
    if interrupted:
        logger.warning("Marked %d interrupted metadata generation(s) as retryable", interrupted)
    start_queue()
    start_publishing()
    start_auto_process()
    live_manager.start()
    try:
        yield
    finally:
        live_manager.shutdown()
        stop_auto_process()
        stop_publishing()
        stop_queue()
        logger.info("ClipForge AI backend stopped")


app = FastAPI(
    title="ClipForge AI",
    description="Local-first AI video clipping: transcribe, detect highlights, review and render vertical clips.",
    version=VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Content-Length", "Accept-Ranges"],
)

register_exception_handlers(app)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "REQUEST_VALIDATION_ERROR",
                "message": "The request payload is invalid.",
                "detail": exc.errors(),
                "hint": "Check the highlighted fields and try again.",
            }
        },
    )


@app.middleware("http")
async def _timing_middleware(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Process-Time-Ms"] = f"{(time.perf_counter() - started) * 1000:.1f}"
    return response


app.include_router(projects.router)
app.include_router(projects.stats_router)
app.include_router(facecam.router)
app.include_router(live.router)
app.include_router(jobs.router)
app.include_router(clips.router)
app.include_router(exports.router)
app.include_router(accounts.router)
app.include_router(publishing.router)
app.include_router(auto_process.router)
app.include_router(auto_edit.router)
app.include_router(system.router)


@app.get("/", tags=["meta"])
def root() -> dict[str, Any]:
    return {
        "app": "ClipForge AI",
        "version": VERSION,
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health", tags=["meta"])
def health() -> dict[str, Any]:
    database_ok = True
    database_error = None
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - defensive
        database_ok = False
        database_error = str(exc)

    from app.workers.runtime import get_queue

    queue = get_queue()
    return {
        "status": "ok" if database_ok else "degraded",
        "app": "ClipForge AI",
        "version": VERSION,
        "env": settings.env,
        "database": {"ok": database_ok, "error": database_error},
        "worker": {
            "running": bool(queue._thread and queue._thread.is_alive()),  # noqa: SLF001
            "current_job_id": queue.current_job_id(),
        },
        "ffmpeg": settings.ffmpeg_available(),
        "ffprobe": settings.ffprobe_available(),
    }
