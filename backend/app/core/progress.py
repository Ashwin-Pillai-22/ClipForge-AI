"""Progress reporting with cancellation support.

Progress numbers are always derived from completed work. There is no timer based
fake percentage anywhere in the codebase.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

from app.core.exceptions import CancelledError


@dataclass
class ProgressState:
    stage: str
    completed: float = 0.0
    total: float = 1.0
    message: str = ""

    @property
    def ratio(self) -> float:
        if self.total <= 0:
            return 0.0
        return max(0.0, min(1.0, self.completed / self.total))


class ProgressReporter:
    """Thread-safe progress sink.

    `on_update` receives (stage, ratio, message) and is expected to persist state.
    """

    def __init__(
        self,
        stage: str,
        total: float,
        on_update: Callable[[str, float, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        start_ratio: float = 0.0,
        end_ratio: float = 1.0,
        message: str = "",
    ):
        self.stage = stage
        self.total = max(float(total), 1e-6)
        self.completed = 0.0
        self._on_update = on_update
        self._cancel = cancel_event
        self.start_ratio = start_ratio
        self.end_ratio = end_ratio
        self.message = message
        self._lock = threading.Lock()
        self._last_emitted = -1.0

    def check_cancelled(self) -> None:
        if self._cancel is not None and self._cancel.is_set():
            raise CancelledError("Job was cancelled by the user.")

    def set_stage(self, stage: str, message: str = "", total: float | None = None) -> None:
        with self._lock:
            self.stage = stage
            if total is not None:
                self.total = max(float(total), 1e-6)
                self.completed = 0.0
            if message:
                self.message = message
            self._emit(force=True)

    def advance(self, amount: float = 1.0, message: str | None = None) -> None:
        self.check_cancelled()
        with self._lock:
            self.completed = min(self.total, self.completed + amount)
            if message is not None:
                self.message = message
            self._emit()

    def update(self, completed: float, message: str | None = None) -> None:
        self.check_cancelled()
        with self._lock:
            self.completed = max(0.0, min(self.total, float(completed)))
            if message is not None:
                self.message = message
            self._emit()

    def _emit(self, force: bool = False) -> None:
        if self._on_update is None:
            return
        ratio = self.start_ratio + (self.end_ratio - self.start_ratio) * (self.completed / self.total)
        # Throttle to 0.5% steps unless forced.
        if not force and abs(ratio - self._last_emitted) < 0.005:
            return
        self._last_emitted = ratio
        try:
            self._on_update(self.stage, ratio, self.message)
        except Exception:  # progress persistence must never break the pipeline
            pass
