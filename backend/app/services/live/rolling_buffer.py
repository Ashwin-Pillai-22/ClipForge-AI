"""Per-session rolling FFmpeg segment buffer.

Each live session owns a directory under ``storage/live/buffer/{session_id}``.
FFmpeg writes short MPEG-TS segments there; the manager keeps a small window and
deletes old segments aggressively. Generated clips are written to
``storage/live/clips`` and are never touched by this cleanup.

Timestamp rules:

* Every FFmpeg launch writes a new ``segments*.csv`` list whose media times are
  relative to that launch. A single wall-clock anchor per launch is persisted in
  ``anchors.json`` the first time the launch is seen and never recomputed. This
  matters because FFmpeg writes buffered segments in bursts, so deriving the
  anchor from whichever files survive cleanup shifts the whole timeline.
* Cleanup is based on the newest usable segment, not the wall clock. A capture
  stall therefore cannot make the buffer delete all of its playable footage.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from app.config import settings
from app.core.exceptions import ConflictError
from app.core.logging import get_logger
from app.services.video_analyzer import probe_media

logger = get_logger("services.live.buffer")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# A gap larger than this means the segments do not form one continuous run.
_GAP_TOLERANCE = 2.0


class IncompleteBufferError(ConflictError):
    """Raised when the requested range is not fully present in the buffer."""

    code = "LIVE_BUFFER_INCOMPLETE"

    def __init__(
        self,
        message: str,
        *,
        earliest: float | None = None,
        latest: float | None = None,
        hint: str | None = None,
        initializing: bool = False,
    ):
        super().__init__(
            message,
            hint=hint or "Wait for more footage, or choose a shorter clip duration.",
            code="LIVE_BUFFER_INCOMPLETE",
        )
        self.earliest = earliest
        self.latest = latest
        # True when capture has not produced any finalized segment yet. Such a
        # failure is temporary and must not permanently fail a detected moment.
        self.initializing = initializing


@dataclass
class Segment:
    path: Path
    start: float
    end: float
    index: int
    complete: bool = True
    # CSV list file that produced this segment. Every FFmpeg launch writes a
    # fresh list, so this identifies a continuous capture run.
    launch: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def _segment_number(path: Path) -> int:
    try:
        return int(path.stem.split("_", 1)[1])
    except (IndexError, ValueError):
        return -1


def _list_index(path: Path) -> int:
    if path.name == "segments.csv":
        return 0
    suffix = path.stem[len("segments_") :] if path.stem.startswith("segments_") else ""
    return int(suffix) if suffix.isdigit() else -1


def reap_stale_captures() -> int:
    """Terminate FFmpeg processes left behind by a crashed backend.

    The capture writes its PID to ``capture.pid`` inside the session buffer.
    Only processes whose command line still references that session directory
    are touched, so unrelated FFmpeg renders are never affected.
    """
    root = settings.live_buffer_dir
    if not root.exists():
        return 0
    try:
        import psutil
    except Exception:  # pragma: no cover - psutil is a declared dependency
        logger.debug("psutil is unavailable; skipping stale FFmpeg cleanup")
        return 0

    reaped = 0
    for pid_path in root.glob("*/capture.pid"):
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except Exception:
            pid_path.unlink(missing_ok=True)
            continue
        if pid == os.getpid():
            continue
        try:
            proc = psutil.Process(pid)
            cmdline = " ".join(proc.cmdline()).lower()
        except Exception:
            pid_path.unlink(missing_ok=True)
            continue
        session_dir = pid_path.parent.name.lower()
        if "ffmpeg" not in cmdline or session_dir not in cmdline:
            # The PID was reused by an unrelated process; never kill it.
            pid_path.unlink(missing_ok=True)
            continue
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                logger.debug("Could not kill stale FFmpeg pid %s", pid, exc_info=True)
        pid_path.unlink(missing_ok=True)
        reaped += 1
        logger.warning("Terminated stale FFmpeg capture (pid=%s, session=%s)", pid, session_dir)
    return reaped


class RollingBufferManager:
    def __init__(
        self,
        session_id: str,
        input_urls: list[str],
        *,
        epoch: datetime,
        segment_sec: float = 3.0,
        buffer_seconds: float = 120.0,
        transcode: bool = False,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        if not input_urls:
            raise ValueError("At least one input URL is required")
        self.session_id = session_id
        self.input_urls = list(input_urls)
        self.epoch = epoch
        self.epoch_ts = epoch.timestamp()
        self.segment_sec = max(2.0, min(4.0, float(segment_sec)))
        self.buffer_seconds = max(self.segment_sec * 2.0, float(buffer_seconds))
        self.transcode = transcode
        self.on_log = on_log
        self.directory = settings.live_buffer_dir / session_id
        self.directory.mkdir(parents=True, exist_ok=True)
        # FFmpeg truncates its segment list on every launch, so each reconnect
        # writes a new list file. Keeping the old list preserves timestamps for
        # segments captured before the drop.
        #
        # A backend restart builds a fresh manager for an existing directory.
        # Continue numbering past whatever is already there instead of
        # overwriting pre-restart segments and their CSV rows.
        self._launch_index = 0
        self._list_path = self.directory / "segments.csv"
        self._advance_launch()
        highest = max((_segment_number(path) for path in self.directory.glob("seg_*.ts")), default=-1)
        self._segment_start_number = highest + 1 if highest >= 0 else 0
        self._lock = threading.RLock()
        self._segments: list[Segment] = []
        self._anchors: dict[str, float] = self._load_anchors()
        self._proc: subprocess.Popen[str] | None = None
        self._stderr_lines: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._alive = False
        self._last_error: str | None = None
        self._last_refresh = 0.0
        self._closed = False
        self._restarts = 0
        self._started_at = time.time()
        self._last_progress_at = time.time()
        self._progress_signature: tuple[int, float | None] = (0, None)
        self._finalized: set[str] = set()

    # ------------------------------------------------------------------
    # Process lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        self._closed = False
        self._launch()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._monitor, name=f"live-buffer-{self.session_id}", daemon=True
            )
            self._thread.start()

    def _launch(self) -> None:
        self._last_error = None
        self._stderr_lines = []
        now = time.time()
        self._started_at = now
        self._last_progress_at = now
        self._progress_signature = (0, None)
        args = self._build_command()
        logger.info("Starting live capture for %s (transcode=%s)", self.session_id, self.transcode)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self._proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            self._alive = True
            self._write_pid(self._proc.pid)
        except Exception as exc:
            self._proc = None
            self._alive = False
            self._last_error = str(exc)
            logger.exception("Could not start FFmpeg for live session %s", self.session_id)
            raise

    def _build_command(self) -> list[str]:
        args: list[str] = [
            settings.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-nostdin",
            "-fflags",
            "+genpts",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
            "-user_agent",
            _USER_AGENT,
            "-i",
            self.input_urls[0],
        ]
        if len(self.input_urls) > 1:
            args.extend(["-user_agent", _USER_AGENT, "-i", self.input_urls[1]])

        args.extend(["-map", "0:v:0"])
        if len(self.input_urls) > 1:
            args.extend(["-map", "1:a:0?"])
        else:
            args.extend(["-map", "0:a:0?"])

        if self.transcode:
            args.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-tune",
                    "zerolatency",
                    "-crf",
                    "23",
                    "-pix_fmt",
                    "yuv420p",
                    # FFmpeg only splits segments on keyframes. Forcing a
                    # keyframe at every segment boundary keeps the rolling
                    # buffer at the configured 2-4s granularity instead of
                    # inheriting libx264's default ~8s GOP.
                    "-force_key_frames",
                    f"expr:gte(t,n_forced*{self.segment_sec:.3f})",
                    "-sc_threshold",
                    "0",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                ]
            )
        else:
            args.extend(["-c", "copy"])

        args.extend(
            [
                "-f",
                "segment",
                "-segment_time",
                f"{self.segment_sec:.3f}",
                "-segment_start_number",
                str(self._segment_start_number),
                "-reset_timestamps",
                "1",
                "-segment_format",
                "mpegts",
                "-segment_list",
                str(self._list_path),
                "-segment_list_type",
                "csv",
                str(self.directory / "seg_%06d.ts"),
            ]
        )
        return args

    def _monitor(self) -> None:
        while not self._stop.is_set():
            try:
                self._refresh()
                if self._proc is not None:
                    code = self._proc.poll()
                    if code is not None:
                        self._alive = False
                        self._drain_stderr()
                        self._last_error = (
                            "\n".join(self._stderr_lines[-6:])
                            or f"FFmpeg exited with code {code}"
                        )
                        logger.warning(
                            "Live capture for %s stopped (code=%s): %s",
                            self.session_id,
                            code,
                            self._last_error[-400:],
                        )
            except Exception:
                logger.exception("Live buffer monitor error for %s", self.session_id)
            self._stop.wait(0.5)

    def _drain_stderr(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            while True:
                line = self._proc.stderr.readline()
                if not line:
                    break
                self._stderr_lines.append(line.strip())
                self._stderr_lines = self._stderr_lines[-40:]
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=4)
        self._terminate_process()
        # The newest segment is closed now. Give it a real CSV row from its
        # probed duration so a final manual clip can use it.
        try:
            self._finalize_partial_segment()
        except Exception:
            logger.debug("Could not finalize the trailing segment", exc_info=True)
        try:
            self._refresh(force=True)
        except Exception:
            pass
        with self._lock:
            # Fallback only when probing failed: the file exists, so treating it
            # as complete lets the user capture a final clip.
            if self._segments and not self._segments[-1].complete:
                self._segments[-1].complete = True
        self._closed = True

    def restart(self, *, transcode: bool | None = None) -> int:
        """Restart capture after an FFmpeg failure while keeping old segments."""
        self._terminate_process()
        try:
            self._finalize_partial_segment()
        except Exception:
            logger.debug("Could not finalize segment before restart", exc_info=True)
        if transcode is not None:
            self.transcode = transcode
        self._restarts += 1
        self._advance_launch()
        highest = max((_segment_number(path) for path in self.directory.glob("seg_*.ts")), default=-1)
        self._segment_start_number = highest + 1 if highest >= 0 else 0
        self._stop.clear()
        self._closed = False
        self._launch()
        return self._segment_start_number

    def _terminate_process(self) -> None:
        proc = self._proc
        self._proc = None
        self._alive = False
        try:
            if proc is None:
                Path(self.directory / "capture.pid").unlink(missing_ok=True)
                return
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
            finally:
                Path(self.directory / "capture.pid").unlink(missing_ok=True)
        except Exception:
            logger.debug("Could not terminate FFmpeg cleanly", exc_info=True)

    def is_alive(self) -> bool:
        return bool(self._proc is not None and self._proc.poll() is None and self._alive)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def _write_pid(self, pid: int) -> None:
        try:
            (self.directory / "capture.pid").write_text(str(pid), encoding="utf-8")
        except OSError:
            logger.debug("Could not persist capture pid", exc_info=True)

    # ------------------------------------------------------------------
    # Launch numbering and anchors
    # ------------------------------------------------------------------

    def _advance_launch(self) -> None:
        indices = {_list_index(path) for path in self.directory.glob("segments*.csv")}
        indices = {index for index in indices if index >= 0}
        self._launch_index = max(indices) + 1 if indices else 0
        self._list_path = (
            self.directory / "segments.csv"
            if self._launch_index == 0
            else self.directory / f"segments_{self._launch_index}.csv"
        )

    def _anchors_path(self) -> Path:
        return self.directory / "anchors.json"

    def _load_anchors(self) -> dict[str, float]:
        path = self._anchors_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        anchors: dict[str, float] = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                try:
                    anchors[str(key)] = float(value)
                except (TypeError, ValueError):
                    continue
        return anchors

    def _save_anchors(self) -> None:
        path = self._anchors_path()
        try:
            temp = path.with_suffix(".json.tmp")
            temp.write_text(json.dumps(self._anchors, sort_keys=True), encoding="utf-8")
            os.replace(temp, path)
        except OSError:
            logger.debug("Could not persist live buffer anchors", exc_info=True)

    # ------------------------------------------------------------------
    # Segment bookkeeping
    # ------------------------------------------------------------------

    def _read_csv(self) -> dict[str, tuple[float, float, str]]:
        rows: dict[str, tuple[float, float, str]] = {}
        for list_path in sorted(self.directory.glob("segments*.csv")):
            if not list_path.exists():
                continue
            try:
                with list_path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                    for row in csv.reader(handle):
                        if len(row) < 3:
                            continue
                        name = Path(row[0].strip()).name
                        try:
                            rows[name] = (float(row[1]), float(row[2]), list_path.name)
                        except ValueError:
                            continue
            except OSError:
                continue
        return rows

    def _refresh(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_refresh < 0.4:
            return
        self._last_refresh = now
        files = sorted(self.directory.glob("seg_*.ts"), key=_segment_number)
        if not files:
            with self._lock:
                self._segments = []
            return

        csv_rows = self._read_csv()
        stats: dict[str, tuple[float, int]] = {}
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            stats[path.name] = (stat.st_mtime, stat.st_size)

        # Anchor each launch exactly once. FFmpeg can write several buffered
        # segments in a burst after a network stall, so per-file mtimes disagree
        # with the media timeline. A persisted per-launch anchor keeps the CSV
        # timeline intact across refreshes, reconnects and backend restarts.
        anchors_changed = False
        by_launch: dict[str, list[tuple[float, float, str]]] = {}
        for name, row in csv_rows.items():
            if name not in stats:
                continue
            by_launch.setdefault(row[2], []).append((row[0], row[1], name))
        for launch, rows in by_launch.items():
            if launch in self._anchors:
                continue
            rows.sort(key=lambda item: item[0])
            for media_start, media_end, name in rows:
                mtime, size = stats.get(name, (0.0, 0))
                if size <= 0 or media_end <= media_start:
                    continue
                self._anchors[launch] = mtime - media_end
                anchors_changed = True
                break
        if anchors_changed:
            self._save_anchors()

        segments: list[Segment] = []
        previous_end_ts: float | None = None
        complete_count = 0
        latest_complete_end: float | None = None
        for path in files:
            mtime, size = stats.get(path.name, (0.0, 0))
            if size <= 0:
                continue
            row = csv_rows.get(path.name)
            if row and row[1] > row[0]:
                anchor = self._anchors.get(row[2], mtime - row[1])
                start_ts = row[0] + anchor
                end_ts = row[1] + anchor
                complete = True
                launch = row[2]
                complete_count += 1
                latest_complete_end = end_ts - self.epoch_ts
            else:
                # In-progress newest file: it becomes usable only after FFmpeg
                # closes it and writes the CSV row. Estimate its span so the UI
                # can still show growth, but never slice it.
                end_ts = mtime
                start_ts = (
                    previous_end_ts
                    if previous_end_ts is not None and previous_end_ts <= end_ts
                    else end_ts - self.segment_sec
                )
                complete = False
                launch = self._list_path.name
            previous_end_ts = end_ts
            if start_ts < 0:
                start_ts = 0.0
            if end_ts <= start_ts:
                end_ts = start_ts + max(0.5, self.segment_sec / 2)
            segments.append(
                Segment(
                    path=path,
                    start=start_ts - self.epoch_ts,
                    end=end_ts - self.epoch_ts,
                    index=_segment_number(path),
                    complete=complete,
                    launch=launch,
                )
            )

        segments.sort(key=lambda segment: (segment.start, segment.index))
        with self._lock:
            self._segments = segments
            signature = (complete_count, round(latest_complete_end, 3) if latest_complete_end is not None else None)
            if signature != self._progress_signature:
                self._progress_signature = signature
                self._last_progress_at = now

    def _finalize_partial_segment(self) -> None:
        """Write a CSV row for the trailing segment after FFmpeg stops.

        The segment is only complete once FFmpeg closes the file; probing now
        gives its real duration instead of an estimate from the write time.
        """
        files = sorted(self.directory.glob("seg_*.ts"), key=_segment_number)
        if not files:
            return
        newest = files[-1]
        if newest.name in self._finalized:
            return
        rows = self._read_csv()
        if newest.name in rows:
            return
        launch_path = self._list_path
        launch_rows = [row for row in rows.values() if row[2] == launch_path.name]
        media_start = max((row[1] for row in launch_rows), default=0.0)
        try:
            from app.services.video_analyzer import probe_media

            info = probe_media(newest, validate=False)
            duration = float(info.duration or 0.0)
        except Exception:
            duration = 0.0
        if duration < 0.25:
            try:
                duration = max(0.25, newest.stat().st_mtime - newest.stat().st_ctime)
            except OSError:
                return
        try:
            with launch_path.open("a", encoding="utf-8", newline="") as handle:
                handle.write(f"{newest.name},{media_start:.6f},{media_start + duration:.6f}\n")
            self._finalized.add(newest.name)
            logger.debug(
                "Finalized trailing live segment %s (%.2fs)", newest.name, duration
            )
        except OSError:
            logger.debug("Could not finalize trailing segment %s", newest, exc_info=True)

    def segments(self, *, complete_only: bool = False) -> list[Segment]:
        self._refresh()
        with self._lock:
            rows = list(self._segments)
        return [segment for segment in rows if segment.complete] if complete_only else rows

    def _usable_rows(self, rows: list[Segment] | None = None) -> list[Segment]:
        """Newest continuous run of finalized segments.

        Every launch is anchored to wall-clock time in ``_refresh``, so segment
        ``start``/``end`` values are already on one media timeline even after a
        reconnect. Only a real gap in that timeline (a stalled or dropped
        stream) makes segments non-contiguous. Breaking on the launch name as
        well used to discard up to ``buffer_seconds`` of perfectly usable
        footage after every FFmpeg restart — sessions with frequent reconnects
        then reported a tiny buffer and clamped moment ranges into nothing.
        The timeline gap check alone is sufficient and correct.
        """
        rows = sorted(rows if rows is not None else self.segments(complete_only=True), key=lambda row: row.start)
        if not rows:
            return []
        run: list[Segment] = [rows[-1]]
        for segment in reversed(rows[:-1]):
            newest = run[0]
            gap = newest.start - segment.end
            if gap > max(_GAP_TOLERANCE, self.segment_sec * 1.5):
                break
            run.insert(0, segment)
        return run

    def usable_range(self) -> tuple[float, float] | None:
        rows = self._usable_rows()
        if not rows:
            return None
        return rows[0].start, rows[-1].end

    def available_seconds(self) -> float:
        span = self.usable_range()
        return 0.0 if span is None else max(0.0, span[1] - span[0])

    def earliest_start(self) -> float | None:
        span = self.usable_range()
        return span[0] if span else None

    def latest_end(self, *, complete_only: bool = False) -> float | None:
        rows = self.segments(complete_only=complete_only)
        return rows[-1].end if rows else None

    def latest_complete_end(self) -> float | None:
        span = self.usable_range()
        return span[1] if span else None

    def stalled_for(self) -> float | None:
        """Seconds since the media timeline last advanced (None while stopped)."""
        if self._stop.is_set() or self._closed:
            return None
        return max(0.0, time.time() - self._last_progress_at)

    def wait_for(self, end_offset: float, timeout: float = 45.0) -> bool:
        deadline = time.time() + max(1.0, timeout)
        while time.time() < deadline:
            latest = self.latest_complete_end()
            if latest is not None and latest >= end_offset - 0.5:
                return True
            if self._stop.is_set() and self._closed:
                break
            time.sleep(0.5)
        return False

    def cleanup(self, *, keep_from: float | None = None) -> int:
        """Delete finalized segments older than the retention window.

        The threshold follows the newest usable segment, not the wall clock, so
        a capture stall cannot empty the buffer. ``keep_from`` protects a range
        that a queued clip still needs.
        """
        self._refresh()
        with self._lock:
            rows = list(self._segments)
        complete = [row for row in rows if row.complete]
        if not complete:
            return 0
        newest_end = max(row.end for row in complete)
        threshold = newest_end - self.buffer_seconds
        if keep_from is not None:
            threshold = min(threshold, keep_from)
        removed = 0
        keep: list[Segment] = []
        for segment in rows:
            if segment.complete and segment.end < threshold:
                try:
                    segment.path.unlink(missing_ok=True)
                    removed += 1
                except OSError as exc:
                    logger.debug("Could not remove segment %s: %s", segment.path, exc)
                    keep.append(segment)
            else:
                keep.append(segment)
        with self._lock:
            self._segments = keep
        if removed:
            logger.debug(
                "Live buffer %s removed %d old segment(s); %.1fs retained",
                self.session_id,
                removed,
                self.available_seconds(),
            )
        return removed

    def discard(self) -> None:
        """Remove the whole per-session buffer directory after a full stop."""
        self.stop()
        try:
            shutil.rmtree(self.directory, ignore_errors=True)
        except Exception:
            logger.debug("Could not remove buffer directory %s", self.directory, exc_info=True)

    # ------------------------------------------------------------------
    # Slicing
    # ------------------------------------------------------------------

    def slice(self, start: float, end: float, output: Path, *, allow_partial: bool = False) -> Path:
        if end <= start:
            raise IncompleteBufferError("Clip end must be after its start.")
        self._refresh(force=True)
        rows = self._usable_rows(self.segments(complete_only=True))
        if not rows:
            raise IncompleteBufferError(
                "The rolling buffer has no finalized footage yet; capture is still initializing.",
                hint="Wait for the first complete segments, then try again.",
                initializing=True,
            )

        earliest = rows[0].start
        latest = rows[-1].end
        requested_start, requested_end = start, end
        logger.info(
            "Slicing live buffer %s: requested %.1f-%.1f (%.1fs), available %.1f-%.1f (%.1fs), partial=%s",
            self.session_id,
            requested_start,
            requested_end,
            requested_end - requested_start,
            earliest,
            latest,
            latest - earliest,
            allow_partial,
        )
        # A window that does not overlap the usable run at all cannot be
        # recovered by clamping: report the real numbers instead of producing
        # the misleading "Not enough usable footage" message.
        if requested_end <= earliest or requested_start >= latest:
            raise IncompleteBufferError(
                f"This clip range ({requested_start:.1f}-{requested_end:.1f}s) has no footage in "
                f"the rolling buffer (available {earliest:.1f}-{latest:.1f}s, "
                f"{latest - earliest:.1f}s). The footage has expired or has not arrived yet.",
                earliest=earliest,
                latest=latest,
                hint="Clip a newer moment, or reconnect to restart capture.",
            )
        if start < earliest - 1.5:
            if not allow_partial:
                raise IncompleteBufferError(
                    f"Clip start ({start:.1f}s) is older than the rolling buffer ({earliest:.1f}s).",
                    earliest=earliest,
                    latest=latest,
                )
            start = earliest
        if end > latest + 0.75:
            if not allow_partial:
                raise IncompleteBufferError(
                    f"Waiting for post-event footage (need {end:.1f}s, have {latest:.1f}s).",
                    earliest=earliest,
                    latest=latest,
                )
            end = latest
        if end - start < 2.0:
            raise IncompleteBufferError(
                f"Only {max(0.0, end - start):.1f}s of the requested "
                f"{requested_end - requested_start:.1f}s is usable "
                f"(buffer {earliest:.1f}-{latest:.1f}s = {latest - earliest:.1f}s).",
                earliest=earliest,
                latest=latest,
            )

        selected = [row for row in rows if row.end > start + 0.05 and row.start < end - 0.05]
        if not selected:
            raise IncompleteBufferError("No buffered segments overlap the requested clip range.")
        if selected[0].start > start + 2.0:
            raise IncompleteBufferError(
                "The first buffered segment starts too late for this clip.",
                earliest=selected[0].start,
                latest=latest,
            )
        if selected[-1].end < end - 1.0 and not allow_partial:
            raise IncompleteBufferError(
                "The buffered segments do not cover the full clip range.",
                earliest=earliest,
                latest=latest,
            )
        # _usable_rows already stops at a real timeline gap. Keep a defensive
        # check here so callers can never silently concatenate across a stalled
        # capture; a plain reconnect with continuous footage is now allowed.
        for previous, following in zip(selected, selected[1:]):
            if following.start - previous.end > max(_GAP_TOLERANCE, self.segment_sec * 1.5):
                raise IncompleteBufferError(
                    "The rolling buffer contains a capture gap. Wait for fresh footage before clipping this range.",
                    earliest=earliest,
                    latest=latest,
                    hint="Capture stalled; new footage is needed for this clip.",
                )

        output.parent.mkdir(parents=True, exist_ok=True)
        concat_path = output.parent / f".concat-{output.stem}.txt"
        first_start = selected[0].start
        offset = max(0.0, start - first_start)
        duration = max(0.5, end - start)
        try:
            with concat_path.open("w", encoding="utf-8") as handle:
                for row in selected:
                    escaped = str(row.path.resolve()).replace("'", "'\\''")
                    handle.write(f"file '{escaped}'\n")

            copy_args = [
                settings.ffmpeg_binary,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_path),
                "-ss",
                f"{offset:.3f}",
                "-t",
                f"{duration:.3f}",
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-avoid_negative_ts",
                "make_zero",
                "-movflags",
                "+faststart",
                str(output),
            ]
            # Stream copy is fast but seeks to the previous keyframe, which can
            # silently shorten the clip. Verify the result and re-encode
            # accurately when the copy lost more than a second.
            copied = self._run(copy_args)
            if copied:
                try:
                    copied_info = probe_media(output, validate=False)
                    copied = copied_info.duration >= duration - 1.0
                except Exception:
                    copied = False
            if not copied:
                encode_args = [
                    settings.ffmpeg_binary,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_path),
                    "-ss",
                    f"{offset:.3f}",
                    "-t",
                    f"{duration:.3f}",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "23",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-avoid_negative_ts",
                    "make_zero",
                    "-movflags",
                    "+faststart",
                    str(output),
                ]
                if not self._run(encode_args):
                    raise IncompleteBufferError("FFmpeg could not assemble the buffered segments.")
        finally:
            concat_path.unlink(missing_ok=True)

        if not output.exists() or output.stat().st_size == 0:
            raise IncompleteBufferError("The assembled clip is empty.")
        info = probe_media(output, validate=False)
        if info.duration < duration - 1.5 and not allow_partial:
            output.unlink(missing_ok=True)
            raise IncompleteBufferError(
                f"The assembled clip is shorter than requested ({info.duration:.1f}s of {duration:.1f}s).",
                earliest=earliest,
                latest=latest,
            )
        return output

    @staticmethod
    def _run(args: list[str]) -> bool:
        try:
            completed = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except Exception:
            logger.exception("FFmpeg segment assembly failed")
            return False
        if completed.returncode != 0:
            logger.warning("FFmpeg segment assembly exited %s: %s", completed.returncode, completed.stderr[-600:])
            return False
        return True

    def status(self) -> dict[str, float | int | bool | str | None]:
        rows = self.segments()
        complete = [row for row in rows if row.complete]
        usable = self._usable_rows(complete)
        usable_seconds = max(0.0, usable[-1].end - usable[0].start) if usable else 0.0
        stalled_for = self.stalled_for()
        alive = self.is_alive()
        # A launch only becomes usable after FFmpeg finalizes its first segment.
        # During a reconnect the previous launch still has complete segments, so
        # checking the current list is what distinguishes "recovering" from
        # "filling" on the new attempt.
        current_rows = [row for row in complete if row.launch == self._list_path.name]
        if not alive and self._last_error:
            state = "error"
        elif not alive:
            state = "initializing" if self._closed and not complete else "recovering"
        elif not complete:
            pending_for = time.time() - self._started_at
            state = "initializing" if pending_for < max(8.0, self.segment_sec * 3) else "filling"
        elif not current_rows:
            state = "recovering"
        elif usable_seconds >= self.buffer_seconds - max(1.0, self.segment_sec):
            state = "ready"
        else:
            state = "filling"
        return {
            "alive": alive,
            "buffer_state": state,
            "segments": len(rows),
            "complete_segments": len(complete),
            "earliest": round(usable[0].start, 2) if usable else None,
            "latest": round(usable[-1].end, 2) if usable else None,
            "buffer_seconds": round(usable_seconds, 2),
            "available_seconds": round(usable_seconds, 2),
            "target_seconds": round(self.buffer_seconds, 2),
            "progress": round(min(1.0, usable_seconds / self.buffer_seconds), 3)
            if self.buffer_seconds > 0
            else 0.0,
            "stalled_for": round(stalled_for, 1) if stalled_for is not None else None,
            "transcode": self.transcode,
            "restarts": self._restarts,
            "error": self._last_error,
        }
