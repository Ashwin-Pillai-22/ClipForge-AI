"""Subprocess helpers with timeouts and readable failures."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.core.exceptions import AppError


@dataclass
class CommandResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def stderr_tail(self) -> str:
        lines = [line for line in self.stderr.strip().splitlines() if line.strip()]
        return "\n".join(lines[-12:])


def run_command(
    args: list[str],
    *,
    timeout: int = 600,
    cwd: Path | None = None,
    check: bool = True,
    error_factory=None,
) -> CommandResult:
    """Run a command without a shell and capture output."""
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise AppError(
            f"Executable not found: {args[0]}",
            hint="Install FFmpeg and make sure ffmpeg/ffprobe are on PATH, or set FFMPEG_BINARY/FFPROBE_BINARY.",
            code="BINARY_MISSING",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise AppError(
            f"Command timed out after {timeout}s: {args[0]}",
            detail=(exc.stderr or "")[-2000:] if isinstance(exc.stderr, str) else None,
            hint="Try a shorter clip or a faster preset.",
            code="COMMAND_TIMEOUT",
        ) from exc

    result = CommandResult(args=args, returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)
    if check and completed.returncode != 0:
        factory = error_factory or AppError
        raise factory(
            f"Command failed ({completed.returncode}): {Path(args[0]).name}",
            detail=result.stderr_tail,
            hint="See the processing log for the full FFmpeg output.",
        )
    return result
