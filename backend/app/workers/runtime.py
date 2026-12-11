"""Process-wide worker queue instance (single worker lane)."""

from __future__ import annotations

from app.workers.processing_worker import process_job
from app.workers.queue import LocalJobQueue

_queue: LocalJobQueue | None = None


def get_queue() -> LocalJobQueue:
    global _queue
    if _queue is None:
        _queue = LocalJobQueue(process_job)
    return _queue


def start_queue() -> None:
    get_queue().start()


def stop_queue() -> None:
    global _queue
    if _queue is not None:
        _queue.stop()
        _queue = None
