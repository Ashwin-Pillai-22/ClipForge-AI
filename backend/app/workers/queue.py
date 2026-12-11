"""Local background job queue.

A single worker lane keeps VRAM usage predictable: whisper and the local LLM
never run at the same time. The interface is intentionally small so a
Redis/Celery implementation can be dropped in later.
"""

from __future__ import annotations

import threading
import time
from typing import Protocol

from sqlalchemy import select, update

from app.core.logging import get_logger
from app.db.models import Job
from app.db.session import session_scope

logger = get_logger("workers.queue")

RUNNING_STATES = ("ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED")
TERMINAL_STATES = ("COMPLETED", "FAILED", "CANCELLED")


class JobQueue(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def notify(self) -> None: ...
    def cancel(self, job_id: str) -> None: ...
    def pause(self, job_id: str) -> None: ...
    def resume(self, job_id: str) -> None: ...


class LocalJobQueue:
    def __init__(self, handler):
        self._handler = handler
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._current_job_id: str | None = None
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._paused_job_id: str | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._recover_orphans()
        self._thread = threading.Thread(target=self._loop, name="clipforge-worker", daemon=True)
        self._thread.start()
        logger.info("Local job worker started")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=8)
        logger.info("Local job worker stopped")

    def notify(self) -> None:
        self._wake.set()

    def cancel(self, job_id: str) -> None:
        with self._lock:
            if self._current_job_id == job_id:
                self._cancel_event.set()
                # A paused worker must wake up to observe the cancellation.
                self._pause_event.clear()
                self._paused_job_id = None

    def pause(self, job_id: str) -> None:
        with self._lock:
            if self._current_job_id == job_id:
                self._pause_event.set()
                self._paused_job_id = job_id

    def resume(self, job_id: str) -> None:
        notify = False
        with self._lock:
            if self._paused_job_id == job_id:
                self._paused_job_id = None
                self._pause_event.clear()
            elif self._current_job_id is None:
                # Queued jobs need the worker loop to re-check the database.
                notify = True
        if notify:
            self.notify()

    def current_job_id(self) -> str | None:
        return self._current_job_id

    def _recover_orphans(self) -> None:
        """Re-queue jobs interrupted by a crash/restart (max 2 attempts)."""
        with session_scope() as db:
            rows = db.execute(select(Job).where(Job.status.in_(RUNNING_STATES))).scalars().all()
            for job in rows:
                payload = dict(job.payload_json or {})
                if "PAUSED" == job.status:
                    payload.pop("_pause_state", None)
                    job.payload_json = payload
                if job.attempts >= 2:
                    job.status = "FAILED"
                    job.error = "Worker stopped while this job was running."
                    job.hint = "Retry the job from the processing page."
                    job.error_code = "WORKER_INTERRUPTED"
                    job.message = "Interrupted by a restart"
                else:
                    job.status = "QUEUED"
                    job.stage = "QUEUED"
                    job.progress = 0.0
                    job.message = "Re-queued after restart"
                    job.error = None
                    job.started_at = None
                logger.warning("Recovered job %s -> %s", job.id, job.status)

    def _claim(self) -> str | None:
        """Claim the highest-value queued job without adding worker lanes.

        A single global lane keeps Whisper and the local LLM from competing for
        VRAM. Within that lane, live preparation and high-score live renders go
        first; ordinary analysis keeps FIFO order at its own priority level.
        """

        with session_scope() as db:
            queued = db.execute(select(Job).where(Job.status == "QUEUED")).scalars().all()
            if not queued:
                return None

            def claim_key(job: Job) -> tuple[int, float, str]:
                payload = job.payload_json or {}
                try:
                    priority = float(payload.get("priority") or 0.0)
                except (TypeError, ValueError):
                    priority = 0.0
                rank = 3 if job.kind == "live_clip" else 2 if job.kind == "render" else 1
                return (-rank, -priority, job.created_at.isoformat() if job.created_at else job.id)

            for job in sorted(queued, key=claim_key):
                result = db.execute(
                    update(Job)
                    .where(Job.id == job.id, Job.status == "QUEUED")
                    .values(status="ANALYZING" if job.kind in ("analyze", "live_clip") else "RENDERING")
                )
                if result.rowcount == 1:
                    return job.id
            return None

    def _loop(self) -> None:
        while not self._stop.is_set():
            job_id = None
            try:
                job_id = self._claim()
            except Exception:
                logger.exception("Failed to claim a job")
                time.sleep(2)

            if not job_id:
                self._wake.wait(timeout=1.0)
                self._wake.clear()
                continue

            with self._lock:
                self._current_job_id = job_id
                self._cancel_event.clear()
                self._pause_event.clear()
                self._paused_job_id = None
            logger.info("Worker picked up job %s", job_id)
            try:
                self._handler(job_id, self._cancel_event, self._pause_event)
            except Exception:
                logger.exception("Unhandled worker error for job %s", job_id)
            finally:
                with self._lock:
                    self._current_job_id = None
                    self._cancel_event.clear()
                    self._pause_event.clear()
                    self._paused_job_id = None
                self._wake.clear()
