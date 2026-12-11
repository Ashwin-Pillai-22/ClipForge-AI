"""Structured logging helpers.

Console logs are human readable; each job also gets a JSONL log file so the UI
can show a truthful, append-only processing log.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.config import settings

_CONFIGURED = False
_LOCK = threading.Lock()

_LEVEL_COLORS = {
    "DEBUG": "\033[36m",
    "INFO": "\033[37m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[41m",
}
_RESET = "\033[0m"


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        color = _LEVEL_COLORS.get(record.levelname, "")
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        base = f"{color}{ts} {record.levelname:<7}{_RESET} {record.name:<28} {record.getMessage()}"
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def configure_logging(level: int = logging.INFO) -> None:
    global _CONFIGURED
    with _LOCK:
        if _CONFIGURED:
            return
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_Formatter())
        root = logging.getLogger()
        root.setLevel(level)
        root.handlers = [handler]
        # Noisy third-party loggers
        for name in ("httpx", "httpcore", "urllib3", "faster_whisper", "multipart"):
            logging.getLogger(name).setLevel(logging.WARNING)
        _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)


class JobLog:
    """Append-only per-job log file (JSONL) plus DB-friendly in-memory tail."""

    def __init__(self, job_id: str, max_memory: int = 400):
        self.job_id = job_id
        self.max_memory = max_memory
        self.path = settings.jobs_log_dir / f"{job_id}.log"
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] = []
        self._logger = get_logger(f"job.{job_id[:8]}")

    def write(self, level: str, message: str, **extra: Any) -> dict[str, Any]:
        entry = {
            "ts": time.time(),
            "level": level.upper(),
            "message": message,
            **extra,
        }
        with self._lock:
            self._entries.append(entry)
            if len(self._entries) > self.max_memory:
                self._entries = self._entries[-self.max_memory :]
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:  # logging must never break processing
                pass
        log_method = getattr(self._logger, level.lower(), self._logger.info)
        suffix = f" {extra}" if extra else ""
        log_method("%s%s", message, suffix)
        return entry

    def info(self, message: str, **extra: Any) -> dict[str, Any]:
        return self.write("info", message, **extra)

    def warning(self, message: str, **extra: Any) -> dict[str, Any]:
        return self.write("warning", message, **extra)

    def error(self, message: str, **extra: Any) -> dict[str, Any]:
        return self.write("error", message, **extra)

    def debug(self, message: str, **extra: Any) -> dict[str, Any]:
        return self.write("debug", message, **extra)

    def tail(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries[-limit:])

    def load_from_disk(self, limit: int = 200) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        entries: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries


def job_log_path(job_id: str) -> Path:
    return settings.jobs_log_dir / f"{job_id}.log"
