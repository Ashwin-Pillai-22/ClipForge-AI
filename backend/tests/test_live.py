"""Live chat scoring, rolling buffer, clip generation, lifecycle and API tests.

Network capture and AI models are not exercised. FFmpeg assembly is replaced by
a fake buffer; the real FFmpeg path is covered by the end-to-end verification.
"""

from __future__ import annotations

import os
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core.exceptions import ConflictError, ValidationError
from app.db.models import (
    Clip,
    Job,
    LiveClip,
    LiveStreamSession,
    Project,
    Transcript,
    ViralMomentDetection,
    utcnow,
)
from app.db.session import init_db, session_scope
from app.main import app
from app.schemas.live import ClipMomentRequest, LiveClipUpdate, ManualClipRequest
from app.services.live import clip_generator as clip_generator_module
from app.services.live import manager as manager_module
from app.services.live.base import ChatMessage, StreamInfo
from app.services.live.chat_monitor import LiveChatMonitor
from app.services.live.chat_pulse import ChatPulseDetector
from app.services.live.clip_generator import (
    DuplicateClipError,
    LiveClipGenerator,
    OverlappingClipError,
)
from app.services.live.rolling_buffer import IncompleteBufferError, RollingBufferManager, Segment
from app.services.video_analyzer import MediaInfo


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _media(duration: float = 50.0, *, has_audio: bool = True) -> MediaInfo:
    return MediaInfo(
        duration=duration,
        width=1920,
        height=1080,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac" if has_audio else None,
        audio_channels=2 if has_audio else None,
        sample_rate=48000 if has_audio else None,
        has_audio=has_audio,
        size_bytes=1024,
    )


class FakeBuffer:
    def __init__(self, *, earliest: float = 0.0, latest: float = 100.0, complete: bool = True):
        self.earliest = earliest
        self.latest = latest
        self.complete = complete
        self.sliced: list[tuple[float, float]] = []

    def wait_for(self, end: float, timeout: float = 45.0) -> bool:
        return self.complete and end <= self.latest + 0.5

    def slice(self, start: float, end: float, output: Path, *, allow_partial: bool = False) -> Path:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"fake-mp4")
        self.sliced.append((start, end))
        return output

    def earliest_start(self) -> float:
        return self.earliest

    def latest_complete_end(self) -> float:
        return self.latest


# ---------------------------------------------------------------------------
# ChatPulse
# ---------------------------------------------------------------------------


def _messages(count: int, *, authors: int = 12, start: float = 0.0, text: str = "clutch insane no way") -> list[ChatMessage]:
    return [
        ChatMessage(
            at=start + index * 0.1,
            author=f"viewer{index % authors}",
            text=f"{text} 🔥😂",
            emojis=["🔥", "😂"],
        )
        for index in range(count)
    ]


def test_chat_pulse_emits_on_multi_signal_spike():
    detector = ChatPulseDetector(window_sec=10, sensitivity=0.5, min_score=55, cooldown_sec=0, merge_sec=0)
    detector.seed(_messages(40))
    score = detector.evaluate(4.0)
    assert score.message_count == 40
    assert score.participant_count == 12
    assert score.signals >= 2
    assert score.score >= 55
    assert score.should_emit is True
    assert "msg/s" in score.reason
    assert score.signals_json["keywords_hit"]


def test_chat_pulse_ignores_single_message():
    detector = ChatPulseDetector(window_sec=10, min_score=55)
    detector.add(ChatMessage(at=1.0, author="a", text="insane clutch"))
    score = detector.evaluate(2.0)
    assert score.should_emit is False
    assert score.message_count == 1


def test_chat_pulse_cooldown_and_merge_suppress_duplicates():
    detector = ChatPulseDetector(window_sec=10, sensitivity=0.5, min_score=50, cooldown_sec=25, merge_sec=5)
    detector.seed(_messages(40))
    first = detector.evaluate(4.0)
    assert first.should_emit is True
    second = detector.evaluate(8.0)
    assert second.should_emit is False
    detector.seed(_messages(40, start=26))
    third = detector.evaluate(35.0)
    assert third.should_emit is True


def test_chat_pulse_sensitivity_moves_threshold():
    strict = ChatPulseDetector(window_sec=10, sensitivity=0.0, min_score=60)
    lenient = ChatPulseDetector(window_sec=10, sensitivity=1.0, min_score=60)
    assert lenient._effective_threshold() < strict._effective_threshold()


def test_chat_receiving_state_falls_back_when_chat_goes_quiet():
    statuses: list[str] = []
    monitor = LiveChatMonitor(
        "chat_idle_test",
        epoch=utcnow(),
        stop_event=threading.Event(),
        on_moment=lambda score: None,
        on_status=lambda status, error=None: statuses.append(status),
    )
    monitor._set_status("RECEIVING")
    monitor._last_message_at = time.monotonic() - 31.0
    monitor._maybe_idle_status()
    assert statuses[-1] == "CONNECTED"

    monitor._set_status("RECEIVING")
    monitor._last_message_at = time.monotonic()
    monitor._maybe_idle_status()
    assert statuses[-1] == "RECEIVING"


# ---------------------------------------------------------------------------
# YouTube chat reader
# ---------------------------------------------------------------------------


class _FakeStop:
    """Event stand-in whose wait() never blocks, so the chat loop is testable."""

    def __init__(self) -> None:
        self.flag = False

    def is_set(self) -> bool:
        return self.flag

    def set(self) -> None:
        self.flag = True

    def wait(self, timeout: float | None = None) -> bool:
        return self.flag


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload

    @property
    def text(self) -> str:
        return ""


def test_youtube_chat_uses_live_chat_messages_path(monkeypatch):
    from app.services.live import youtube_live

    calls: list[tuple[str, dict]] = []
    pages = [
        # Initial history is recorded but must not be emitted.
        {
            "items": [
                {
                    "id": "hist-1",
                    "snippet": {"displayMessage": "old", "publishedAt": "2026-11-15T09:59:00Z"},
                    "authorDetails": {"displayName": "viewer"},
                }
            ],
            "pollingIntervalMillis": 1000,
        },
        # The next page repeats the history id (dedupe) plus one new message.
        {
            "items": [
                {
                    "id": "hist-1",
                    "snippet": {"displayMessage": "old", "publishedAt": "2026-11-15T09:59:00Z"},
                    "authorDetails": {"displayName": "viewer"},
                },
                {
                    "id": "msg-1",
                    "snippet": {
                        "displayMessage": "clutch!!",
                        "publishedAt": "2026-11-15T10:00:01Z",
                    },
                    "authorDetails": {"displayName": "viewer"},
                },
            ],
            "pollingIntervalMillis": 1000,
        },
    ]
    state = {"page": 0}

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("params") or {}))
        page = pages[min(state["page"], len(pages) - 1)]
        state["page"] += 1
        return _FakeResponse(200, page)

    monkeypatch.setattr(youtube_live.httpx, "get", fake_get)
    stop = _FakeStop()
    source = youtube_live.YouTubeChatSource(
        "vid123", epoch=datetime(2026, 11, 15, 10, 0, 0, tzinfo=timezone.utc), stop_event=stop
    )
    monkeypatch.setattr(source, "_token", lambda **kwargs: "token")
    monkeypatch.setattr(source, "_resolve_chat_id", lambda token: "chat123")

    received: list[ChatMessage] = []
    statuses: list[str] = []

    def on_message(message: ChatMessage) -> None:
        received.append(message)
        stop.set()

    source._run(on_message, lambda status, error=None: statuses.append(status))

    assert calls[0][0] == "https://www.googleapis.com/youtube/v3/liveChat/messages"
    assert calls[0][1]["liveChatId"] == "chat123"
    assert [message.text for message in received] == ["clutch!!"]
    assert "CONNECTED" in statuses


def test_youtube_chat_404_marks_unavailable_without_looping(monkeypatch):
    from app.services.live import youtube_live

    monkeypatch.setattr(
        youtube_live.httpx, "get", lambda url, **kwargs: _FakeResponse(404)
    )
    stop = _FakeStop()
    source = youtube_live.YouTubeChatSource(
        "vid123", epoch=datetime(2026, 11, 15, 10, 0, 0, tzinfo=timezone.utc), stop_event=stop
    )
    monkeypatch.setattr(source, "_token", lambda: "token")

    resolutions = iter(["chat123", None])
    monkeypatch.setattr(source, "_resolve_chat_id", lambda token: next(resolutions))

    statuses: list[str] = []
    source._run(lambda message: None, lambda status, error=None: statuses.append(status))

    assert statuses[-1] == "UNAVAILABLE"
    assert "RECONNECTING" in statuses


def test_youtube_first_poll_emits_messages_after_session_start(monkeypatch):
    from app.services.live import youtube_live

    page = {
        "items": [
            {
                "id": "old",
                "snippet": {"displayMessage": "before capture", "publishedAt": "2026-11-15T09:59:00Z"},
                "authorDetails": {"displayName": "old-viewer"},
            },
            {
                "id": "new",
                "snippet": {"displayMessage": "clutch!!", "publishedAt": "2026-11-15T10:00:01Z"},
                "authorDetails": {"displayName": "viewer"},
            },
        ],
        "pollingIntervalMillis": 1000,
    }
    monkeypatch.setattr(youtube_live.httpx, "get", lambda url, **kwargs: _FakeResponse(200, page))
    stop = _FakeStop()
    source = youtube_live.YouTubeChatSource(
        "vid123", epoch=datetime(2026, 11, 15, 10, 0, 0, tzinfo=timezone.utc), stop_event=stop
    )
    monkeypatch.setattr(source, "_token", lambda **kwargs: "token")
    monkeypatch.setattr(source, "_resolve_chat_id", lambda token: "chat123")

    received: list[ChatMessage] = []
    statuses: list[str] = []

    def on_message(message: ChatMessage) -> None:
        received.append(message)
        stop.set()

    source._run(on_message, lambda status, error=None: statuses.append(status))

    assert [message.text for message in received] == ["clutch!!"]
    assert statuses[:3] == ["CONNECTING", "CONNECTED", "RECEIVING"]


# ---------------------------------------------------------------------------
# Twitch chat reader
# ---------------------------------------------------------------------------


class _FakeIRCSocket:
    def __init__(self, lines: list[str]) -> None:
        self.payload = ("\r\n".join(lines) + "\r\n").encode("utf-8")
        self.offset = 0
        self.sent: list[str] = []

    def settimeout(self, timeout: float) -> None:
        pass

    def recv(self, size: int) -> bytes:
        if self.offset >= len(self.payload):
            return b""
        chunk = self.payload[self.offset : self.offset + size]
        self.offset += len(chunk)
        return chunk

    def sendall(self, data: bytes) -> None:
        self.sent.append(data.decode("utf-8").strip())

    def close(self) -> None:
        pass


def test_twitch_chat_pings_and_accepts_tagged_and_untagged_messages(monkeypatch):
    from app.services.live import twitch_live

    sock = _FakeIRCSocket(
        [
            "PING :tmi.twitch.tv",
            "@display-name=Viewer;emotes=25:0-3 :viewer!viewer@viewer.tmi.twitch.tv PRIVMSG #chan :Kappa hello",
            ":other!other@other.tmi.twitch.tv PRIVMSG #chan :untagged message",
        ]
    )
    monkeypatch.setattr(twitch_live.socket, "create_connection", lambda *a, **k: sock)
    stop = _FakeStop()
    source = twitch_live.TwitchChatSource("chan", epoch=datetime.now(timezone.utc), stop_event=stop)

    received: list[ChatMessage] = []
    statuses: list[str] = []

    def on_message(message: ChatMessage) -> None:
        received.append(message)
        if len(received) == 2:
            stop.set()

    source._run(on_message, lambda status, error=None: statuses.append(status))

    assert "PONG :tmi.twitch.tv" in sock.sent
    assert [message.author for message in received] == ["Viewer", "other"]
    assert received[0].emojis == ["emote"]
    assert statuses[:3] == ["CONNECTING", "CONNECTED", "RECEIVING"]


# ---------------------------------------------------------------------------
# Rolling buffer bookkeeping
# ---------------------------------------------------------------------------


def test_rolling_buffer_cleanup_keeps_protected_and_recent_segments(tmp_path, monkeypatch):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=2,
        buffer_seconds=10,
    )
    buffer.directory = tmp_path
    paths = []
    for index in range(5):
        path = tmp_path / f"seg_{index:06d}.ts"
        path.write_bytes(b"x")
        paths.append(path)
    now = time.time() - buffer.epoch_ts
    buffer._segments = [
        Segment(path=paths[0], start=now - 100, end=now - 90, index=0, complete=True),
        Segment(path=paths[1], start=now - 40, end=now - 30, index=1, complete=True),
        Segment(path=paths[2], start=now - 20, end=now - 10, index=2, complete=True),
        Segment(path=paths[3], start=now - 5, end=now - 3, index=3, complete=True),
        Segment(path=paths[4], start=now - 2, end=now, index=4, complete=False),
    ]
    monkeypatch.setattr(buffer, "_refresh", lambda force=False: None)
    removed = buffer.cleanup(keep_from=now - 95)
    assert removed == 0  # keep_from protects everything newer than -95
    removed = buffer.cleanup()
    assert removed >= 2
    assert paths[4].exists()
    assert buffer.latest_complete_end() == pytest.approx(now - 3)


def test_rolling_buffer_restart_continues_segment_numbering_and_csv(tmp_path, monkeypatch):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
    )
    buffer.directory = tmp_path
    (tmp_path / "seg_000000.ts").write_bytes(b"x")
    (tmp_path / "seg_000001.ts").write_bytes(b"x")
    (tmp_path / "segments.csv").write_text(
        "seg_000000.ts,0.000000,3.000000\nseg_000001.ts,3.000000,6.000000\n", encoding="utf-8"
    )
    monkeypatch.setattr(buffer, "_terminate_process", lambda: None)
    monkeypatch.setattr(buffer, "_launch", lambda: None)
    buffer.restart()
    assert buffer._segment_start_number == 2
    assert buffer._list_path.name == "segments_1.csv"
    assert "-segment_start_number" in buffer._build_command()

    (tmp_path / "seg_000002.ts").write_bytes(b"x")
    (tmp_path / "segments_1.csv").write_text(
        "seg_000002.ts,6.000000,9.000000\n", encoding="utf-8"
    )
    rows = buffer._read_csv()
    assert set(rows) == {"seg_000000.ts", "seg_000001.ts", "seg_000002.ts"}


def test_rolling_buffer_slice_rejects_empty_buffer():
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
    )
    with pytest.raises(IncompleteBufferError):
        buffer.slice(0, 10, settings.live_clips_dir / "nope.mp4")


def test_rolling_buffer_rejects_range_beyond_footage(monkeypatch, tmp_path):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
    )
    segment = tmp_path / "seg_000000.ts"
    segment.write_bytes(b"x")
    monkeypatch.setattr(buffer, "_refresh", lambda force=False: None)
    monkeypatch.setattr(buffer, "segments", lambda complete_only=False: [Segment(segment, 0, 10, 0, True)])
    with pytest.raises(IncompleteBufferError) as exc:
        buffer.slice(2, 20, tmp_path / "out.mp4")
    assert "post-event" in str(exc.value).lower()


def test_rolling_buffer_anchor_stays_stable_after_cleanup(tmp_path, monkeypatch):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
        buffer_seconds=120,
    )
    buffer.directory = tmp_path
    base = buffer.epoch_ts
    first = tmp_path / "seg_000000.ts"
    second = tmp_path / "seg_000001.ts"
    first.write_bytes(b"x")
    second.write_bytes(b"x")
    # FFmpeg writes buffered segments in a burst: mtimes are nearly identical.
    os.utime(first, (base + 3.0, base + 3.0))
    os.utime(second, (base + 3.15, base + 3.15))
    (tmp_path / "segments.csv").write_text(
        "seg_000000.ts,0.000000,3.000000\nseg_000001.ts,3.000000,6.000000\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(buffer, "_finalize_partial_segment", lambda: None)
    buffer._refresh(force=True)
    rows = {row.path.name: row for row in buffer.segments(complete_only=True)}
    assert rows["seg_000000.ts"].start == pytest.approx(0.0, abs=0.1)
    assert rows["seg_000001.ts"].start == pytest.approx(3.0, abs=0.1)
    assert (tmp_path / "anchors.json").exists()

    # Cleanup removes the first segment. Recomputing the anchor from the
    # survivor's mtime would shift segment 1 back by ~3 seconds.
    first.unlink()
    buffer._refresh(force=True)
    rows = {row.path.name: row for row in buffer.segments(complete_only=True)}
    assert rows["seg_000001.ts"].start == pytest.approx(3.0, abs=0.1)
    assert rows["seg_000001.ts"].end == pytest.approx(6.0, abs=0.1)


def test_rolling_buffer_cleanup_ignores_wall_clock_stall(monkeypatch, tmp_path):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
        buffer_seconds=120,
    )
    buffer.directory = tmp_path
    paths = []
    for index in range(3):
        path = tmp_path / f"seg_{index:06d}.ts"
        path.write_bytes(b"x")
        paths.append(path)
    # Capture stalled: media timeline ends at 60s while the wall clock has
    # moved on by ten minutes. Wall-clock cleanup would delete everything.
    buffer._segments = [
        Segment(path=paths[0], start=0, end=30, index=0, complete=True),
        Segment(path=paths[1], start=30, end=60, index=1, complete=True),
        Segment(path=paths[2], start=60, end=63, index=2, complete=False),
    ]
    monkeypatch.setattr(buffer, "_refresh", lambda force=False: None)
    assert buffer.cleanup() == 0
    assert all(path.exists() for path in paths)
    assert buffer.latest_complete_end() == pytest.approx(60.0)


def test_rolling_buffer_reports_real_states(monkeypatch, tmp_path):
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
        buffer_seconds=60,
    )
    buffer.directory = tmp_path
    monkeypatch.setattr(buffer, "is_alive", lambda: True)
    monkeypatch.setattr(buffer, "_refresh", lambda force=False: None)

    buffer._segments = []
    assert buffer.status()["buffer_state"] == "initializing"

    path = tmp_path / "seg_000000.ts"
    path.write_bytes(b"x")
    buffer._segments = [
        Segment(path=path, start=100, end=130, index=0, complete=True, launch="segments.csv")
    ]
    status = buffer.status()
    assert status["buffer_state"] == "filling"
    assert status["buffer_seconds"] == pytest.approx(30.0)
    assert status["progress"] == pytest.approx(0.5)

    path2 = tmp_path / "seg_000001.ts"
    path2.write_bytes(b"x")
    buffer._segments.append(
        Segment(path=path2, start=130, end=160, index=1, complete=True, launch="segments.csv")
    )
    status = buffer.status()
    assert status["buffer_state"] == "ready"
    assert status["available_seconds"] == pytest.approx(60.0)

    # A reconnect starts a new launch; until its first segment is finalized it
    # is still recovering, but contiguous footage from the old launch remains
    # usable and must not be discarded just because the launch name changed.
    buffer._launch_index = 1
    buffer._list_path = tmp_path / "segments_1.csv"
    assert buffer.status()["buffer_state"] == "recovering"
    path3 = tmp_path / "seg_000002.ts"
    path3.write_bytes(b"x")
    buffer._segments.append(
        Segment(path=path3, start=160, end=163, index=2, complete=True, launch="segments_1.csv")
    )
    status = buffer.status()
    assert status["buffer_state"] == "ready"
    assert status["available_seconds"] == pytest.approx(63.0)

    monkeypatch.setattr(buffer, "is_alive", lambda: False)
    buffer._last_error = None
    assert buffer.status()["buffer_state"] == "recovering"
    buffer._last_error = "FFmpeg exited with code 1"
    assert buffer.status()["buffer_state"] == "error"


def _write_launch(tmp_path: Path, base: float, first_index: int, count: int, *, start_at: float) -> None:
    """Write finalized segments for one FFmpeg launch with a wall-clock offset."""
    rows: list[str] = []
    for offset in range(count):
        index = first_index + offset
        path = tmp_path / f"seg_{index:06d}.ts"
        path.write_bytes(b"x")
        end = start_at + (offset + 1) * 3.0
        os.utime(path, (base + end, base + end))
        rows.append(f"seg_{index:06d}.ts,{offset * 3.0:.6f},{offset * 3.0 + 3.0:.6f}\n")
    name = "segments.csv" if first_index == 0 else f"segments_{first_index // 10}.csv"
    (tmp_path / name).write_text("".join(rows), encoding="utf-8")


def test_rolling_buffer_keeps_contiguous_footage_across_reconnects(tmp_path):
    """A reconnect with no media gap must not erase the usable buffer."""
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
        buffer_seconds=120,
    )
    buffer.directory = tmp_path
    base = buffer.epoch_ts
    _write_launch(tmp_path, base, 0, 10, start_at=0.0)
    _write_launch(tmp_path, base, 10, 10, start_at=30.0)
    buffer._refresh(force=True)

    assert len(buffer.segments(complete_only=True)) == 20
    assert len({row.launch for row in buffer.segments(complete_only=True)}) == 2
    assert buffer.usable_range() == pytest.approx((0.0, 60.0), abs=0.2)
    assert buffer.available_seconds() == pytest.approx(60.0, abs=0.2)


def test_rolling_buffer_breaks_on_real_capture_gap(tmp_path):
    """A stalled capture is a real timeline gap and must still split the run."""
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
        segment_sec=3,
        buffer_seconds=120,
    )
    buffer.directory = tmp_path
    base = buffer.epoch_ts
    _write_launch(tmp_path, base, 0, 10, start_at=0.0)
    _write_launch(tmp_path, base, 10, 10, start_at=60.0)  # 30s downtime
    buffer._refresh(force=True)

    assert buffer.usable_range() == pytest.approx((60.0, 90.0), abs=0.2)
    assert buffer.available_seconds() == pytest.approx(30.0, abs=0.2)


def test_rolling_buffer_slice_reports_no_overlap_with_actual_numbers(monkeypatch, tmp_path):
    """Expired footage gets an actionable error, not a generic short-buffer one."""
    buffer = RollingBufferManager(
        f"lvs_{uuid.uuid4().hex[:12]}",
        ["https://example.com/live.m3u8"],
        epoch=utcnow(),
    )
    rows = [
        Segment(tmp_path / f"seg_{i}.ts", 100.0 + i * 3, 103.0 + i * 3, i, True)
        for i in range(20)
    ]
    monkeypatch.setattr(buffer, "_refresh", lambda force=False: None)
    monkeypatch.setattr(buffer, "segments", lambda complete_only=False: rows)
    with pytest.raises(IncompleteBufferError) as exc:
        buffer.slice(50, 60, tmp_path / "out.mp4")
    message = str(exc.value)
    assert "rolling buffer" in message.lower()
    assert "100.0" in message and "160.0" in message
    assert "not enough usable footage" not in message.lower()


def _detected_moment(session_id: str, at: float, *, status: str = "DETECTED") -> str:
    with session_scope() as db:
        row = ViralMomentDetection(
            session_id=session_id,
            at=at,
            window_start=at - 12.0,
            window_end=at,
            score=70.0,
            signals_json={},
            reason="Chat spike.",
            status=status,
        )
        db.add(row)
        db.flush()
        return row.id


def _runtime(session_id: str, buffer: FakeBuffer, **config):
    settings_config = manager_module.default_config()
    settings_config.update({"pre_event_sec": 40.0, "post_event_sec": 10.0, **config})
    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="youtube",
        url="https://example.com",
        epoch=utcnow(),
        config=settings_config,
        status="CONNECTED",
    )
    runtime.buffer = buffer
    return runtime


def _session(status: str = "CONNECTED") -> str:
    init_db()
    with session_scope() as db:
        row = LiveStreamSession(
            id=f"lvs_{uuid.uuid4().hex[:20]}",
            url="https://www.youtube.com/watch?v=abcdefghijk",
            platform="youtube",
            title="Test stream",
            stream_title="Test stream",
            status=status,
            chat_status="CONNECTED",
            last_heartbeat_at=utcnow() - timedelta(hours=1),
            config_json={},
        )
        db.add(row)
        db.flush()
        return row.id


def _cancel_jobs(project_id: str) -> None:
    """Keep the shared worker lane from claiming fake test captures."""
    with session_scope() as db:
        for job in db.query(Job).filter(Job.project_id == project_id).all():
            job.status = "CANCELLED"
            job.stage = "CANCELLED"


def test_clip_generator_creates_hidden_project_and_job(monkeypatch):
    session_id = _session()
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(
        session_id,
        FakeBuffer(latest=100),
        platform="youtube",
        stream_title="Test stream",
        source_url="https://www.youtube.com/watch?v=abcdefghijk",
    )
    clip_id = generator.generate(40, 90, mode="auto", viral_score=82.5, reason="spike")
    with session_scope() as db:
        live_clip = db.get(LiveClip, clip_id)
        assert live_clip is not None
        assert live_clip.status == "PROCESSING"
        assert live_clip.processing_status == "QUEUED"
        assert live_clip.viral_score == pytest.approx(82.5)
        project = db.get(Project, live_clip.project_id)
        assert project is not None and project.source_type == "live"
        assert Path(project.source_path or "").exists()
        clip = db.get(Clip, live_clip.clip_id)
        assert clip is not None and clip.start == 0.0 and clip.end == pytest.approx(50.0)
        job = db.query(Job).filter(Job.project_id == project.id).one()
        assert job.kind == "live_clip"
        assert job.payload_json["live_clip_id"] == clip_id


def test_pick_hls_formats_selects_separate_audio_rendition():
    from app.services.live.resolve import pick_hls_formats

    info = {
        "formats": [
            {
                "format_id": "270",
                "url": "https://example.com/video.m3u8",
                "protocol": "m3u8_native",
                "vcodec": "avc1.640028",
                "acodec": None,
                "height": 1080,
            },
            {
                "format_id": "234",
                "url": "https://example.com/audio.m3u8",
                "protocol": "m3u8_native",
                "vcodec": "none",
                "acodec": None,
            },
        ]
    }
    video, audio = pick_hls_formats(info)
    assert video["format_id"] == "270"
    assert audio is not None and audio["format_id"] == "234"


def test_clip_generator_probes_without_upload_validation(monkeypatch):
    session_id = _session()
    seen: dict[str, object] = {}

    def fake_probe(path, **kwargs):
        seen.update(kwargs)
        return _media(50.0, has_audio=False)

    monkeypatch.setattr(clip_generator_module, "probe_media", fake_probe)
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u"
    )
    clip_id = generator.generate(0, 50, mode="manual")
    assert seen.get("validate") is False
    with session_scope() as db:
        live_clip = db.get(LiveClip, clip_id)
        assert live_clip is not None
        project = db.get(Project, live_clip.project_id)
        assert project is not None and project.has_audio is False
        _cancel_jobs(project.id)


def test_clip_generator_rejects_overlap(monkeypatch):
    session_id = _session()
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u")
    generator.generate(0, 50, mode="manual")
    with pytest.raises(OverlappingClipError):
        generator.generate(10, 60, mode="auto")


def test_clip_generator_never_silently_creates_incomplete_clip(monkeypatch):
    session_id = _session()
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(10.0))
    generator = LiveClipGenerator(
        session_id, FakeBuffer(latest=40, complete=False), platform="youtube", stream_title="T", source_url="u"
    )
    with pytest.raises(IncompleteBufferError):
        generator.generate(0, 50, mode="auto")
    with session_scope() as db:
        assert db.query(LiveClip).filter(LiveClip.session_id == session_id).count() == 0


def test_moment_failure_preserves_detection_reason():
    session_id = _session()
    with session_scope() as db:
        moment = ViralMomentDetection(
            session_id=session_id,
            at=10.0,
            window_start=5.0,
            window_end=10.0,
            score=88.0,
            signals_json={},
            reason="Chat velocity spiked 4x with reaction keywords.",
            status="DETECTED",
        )
        db.add(moment)
        db.flush()
        moment_id = moment.id

    manager_module.manager._set_moment(moment_id, "FAILED", error="The captured clip file was missing.")

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None
        assert stored.status == "FAILED"
        assert stored.reason == "Chat velocity spiked 4x with reaction keywords."
        assert stored.error == "The captured clip file was missing."


def test_clip_generator_marks_moment_clipped(monkeypatch):
    session_id = _session()
    with session_scope() as db:
        moment = ViralMomentDetection(
            session_id=session_id,
            at=10.0,
            window_start=5.0,
            window_end=10.0,
            score=88.0,
            signals_json={},
            reason="Chat velocity spiked 4x with reaction keywords.",
            status="DETECTED",
        )
        db.add(moment)
        db.flush()
        moment_id = moment.id

    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u"
    )
    clip_id = generator.generate(0, 50, mode="auto", moment_id=moment_id, reason="Chat velocity spiked.")

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None
        assert stored.status == "CLIPPED"
        assert stored.live_clip_id == clip_id
        # The detection explanation is never overwritten by clip generation.
        assert stored.reason == "Chat velocity spiked 4x with reaction keywords."
        assert stored.error is None
        live_clip = db.get(LiveClip, clip_id)
        assert live_clip is not None
        _cancel_jobs(live_clip.project_id)


def test_clip_generator_clamps_partial_range_and_records_signals(monkeypatch):
    session_id = _session()
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    # Only 10..100s is usable, so a request starting at 0 must be clamped
    # forward instead of rejected or silently labeled as the original range.
    generator = LiveClipGenerator(
        session_id, FakeBuffer(earliest=10.0, latest=100.0), platform="youtube", stream_title="T", source_url="u"
    )
    clip_id = generator.generate(0, 60, mode="manual", allow_partial=True)
    with session_scope() as db:
        live_clip = db.get(LiveClip, clip_id)
        assert live_clip is not None
        assert live_clip.start_offset == pytest.approx(10.0)
        assert live_clip.end_offset == pytest.approx(60.0)
        assert live_clip.signals_json["requested_start"] == pytest.approx(0.0)
        assert live_clip.signals_json["requested_end"] == pytest.approx(60.0)
        assert live_clip.signals_json["clamped"] is True
        _cancel_jobs(live_clip.project_id)


def test_clip_generator_reuses_existing_moment_clip(monkeypatch):
    session_id = _session()
    with session_scope() as db:
        moment = ViralMomentDetection(
            session_id=session_id,
            at=10.0,
            window_start=5.0,
            window_end=10.0,
            score=90.0,
            signals_json={},
            reason="Chat spike.",
            status="PENDING",
        )
        db.add(moment)
        db.flush()
        moment_id = moment.id

    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u"
    )
    first = generator.generate(0, 50, mode="auto", moment_id=moment_id)
    # A second worker (or a manual click) must reuse the clip rather than
    # creating a duplicate or tripping the overlap guard.
    second = generator.generate(0, 50, mode="auto", moment_id=moment_id)
    assert first == second
    with session_scope() as db:
        assert db.query(LiveClip).filter(LiveClip.session_id == session_id).count() == 1
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None and stored.live_clip_id == first
        _cancel_jobs(db.get(LiveClip, first).project_id)


def test_delete_live_clip_removes_rows_and_files(monkeypatch):
    session_id = _session()
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(20.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    generator = LiveClipGenerator(session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u")
    clip_id = generator.generate(0, 20, mode="manual")
    with session_scope() as db:
        live_clip = db.get(LiveClip, clip_id)
        source = Path(live_clip.file_path)
        project_id = live_clip.project_id
    assert source.exists()
    assert LiveClipGenerator.delete_clip(clip_id) is True
    assert not source.exists()
    with session_scope() as db:
        assert db.get(LiveClip, clip_id) is None
        assert db.get(Project, project_id) is None


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------


class FakeRuntimeBuffer:
    def __init__(self):
        self.stopped = False
        self.discarded = False

    def stop(self):
        self.stopped = True

    def discard(self):
        self.discarded = True


def test_pause_resume_and_stop_keep_generated_clips(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(20.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    clip_id = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u"
    ).generate(0, 20, mode="manual")

    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="youtube",
        url="https://example.com",
        epoch=utcnow(),
        config=manager_module.default_config(),
        status="CONNECTED",
    )
    runtime.buffer = FakeRuntimeBuffer()
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            row = manager_module.manager.pause_session(db, session_id)
            assert row.status == "PAUSED"
            assert runtime.auto_clip is False
            row = manager_module.manager.resume_session(db, session_id)
            assert row.status == "CONNECTED"
            row = manager_module.manager.stop_session(db, session_id, status="STOPPED")
            assert row.status == "STOPPED"
            assert row.chat_status == "STOPPED"
    finally:
        manager_module.manager._drop_runtime(session_id)
    with session_scope() as db:
        assert db.get(LiveClip, clip_id) is not None
        assert Path(db.get(LiveClip, clip_id).file_path).exists()


def test_manual_clip_requires_active_capture():
    init_db()
    session_id = _session("CONNECTED")
    with session_scope() as db:
        with pytest.raises(ConflictError) as exc:
            manager_module.manager.manual_clip(db, session_id, ManualClipRequest(duration_sec=30))
        assert exc.value.code == "LIVE_NOT_CAPTURING"


def test_manual_clip_uses_available_footage_for_longer_request(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(45.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="youtube",
        url="https://example.com",
        epoch=utcnow(),
        config=manager_module.default_config(),
        status="CONNECTED",
    )
    runtime.buffer = FakeBuffer(earliest=0.0, latest=45.0)
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            # A 60s request with 45s of usable footage must produce a real 45s
            # clip instead of failing because the full 120s target is missing.
            out = manager_module.manager.manual_clip(
                db, session_id, ManualClipRequest(duration_sec=60)
            )
        assert out.duration == pytest.approx(45.0, abs=0.5)
        assert out.start_offset == pytest.approx(0.0, abs=0.5)
        assert out.end_offset == pytest.approx(45.0, abs=0.5)
        assert out.signals_json["requested_duration"] == pytest.approx(60.0)
        assert runtime.buffer.sliced == [(0.0, 45.0)]
    finally:
        manager_module.manager._drop_runtime(session_id)
    with session_scope() as db:
        _cancel_jobs(db.get(LiveClip, out.id).project_id)


def test_manual_clip_uses_partially_populated_buffer(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(25.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    runtime = _runtime(session_id, FakeBuffer(earliest=20.0, latest=45.0))
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            out = manager_module.manager.manual_clip(db, session_id, ManualClipRequest(duration_sec=60))
        assert out.start_offset == pytest.approx(20.0)
        assert out.end_offset == pytest.approx(45.0)
        assert runtime.buffer.sliced == [(20.0, 45.0)]
    finally:
        manager_module.manager._drop_runtime(session_id)
    with session_scope() as db:
        _cancel_jobs(db.get(LiveClip, out.id).project_id)


def test_clip_moment_uses_actual_timestamp_and_clamps_pre_roll(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    moment_id = _detected_moment(session_id, 45.0)
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(25.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    runtime = _runtime(session_id, FakeBuffer(earliest=30.0, latest=60.0))
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            out = manager_module.manager.clip_moment(
                db, session_id, moment_id, ClipMomentRequest()
            )
        # Moment at 45s with 40s pre-roll wants 5-55s; only 30-60s is buffered.
        assert runtime.buffer.sliced == [(30.0, 55.0)]
        assert out.start_offset == pytest.approx(30.0)
        assert out.end_offset == pytest.approx(55.0)
        assert out.signals_json["requested_start"] == pytest.approx(5.0)
        assert out.signals_json["requested_end"] == pytest.approx(55.0)
        assert out.signals_json["clamped"] is True
        with session_scope() as db:
            moment = db.get(ViralMomentDetection, moment_id)
            assert moment.status == "CLIPPED"
            assert moment.live_clip_id == out.id
    finally:
        manager_module.manager._drop_runtime(session_id)
    with session_scope() as db:
        _cancel_jobs(db.get(LiveClip, out.id).project_id)


def test_clip_moment_near_latest_does_not_wait_for_missing_post_roll(monkeypatch):
    class RecordingBuffer(FakeBuffer):
        def __init__(self) -> None:
            super().__init__(earliest=0.0, latest=100.0)
            self.timeouts: list[float] = []

        def wait_for(self, end: float, timeout: float = 45.0) -> bool:
            self.timeouts.append(timeout)
            return super().wait_for(end, timeout)

    init_db()
    session_id = _session("CONNECTED")
    moment_id = _detected_moment(session_id, 95.0)
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(45.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    buffer = RecordingBuffer()
    runtime = _runtime(session_id, buffer)
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            out = manager_module.manager.clip_moment(
                db, session_id, moment_id, ClipMomentRequest()
            )
        # 55-105s was requested; 55-100s is genuinely available and is used.
        assert buffer.sliced == [(55.0, 100.0)]
        assert out.duration == pytest.approx(45.0)
        assert max(buffer.timeouts) <= 3.0
    finally:
        manager_module.manager._drop_runtime(session_id)
    with session_scope() as db:
        _cancel_jobs(db.get(LiveClip, out.id).project_id)


def test_clip_moment_reports_expired_footage_with_actual_numbers(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    moment_id = _detected_moment(session_id, 40.0)
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(10.0))
    runtime = _runtime(session_id, FakeBuffer(earliest=100.0, latest=160.0))
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            with pytest.raises(IncompleteBufferError) as exc:
                manager_module.manager.clip_moment(
                    db, session_id, moment_id, ClipMomentRequest()
                )
        message = str(exc.value)
        assert "100.0" in message and "160.0" in message
        assert "not enough usable footage" not in message.lower()
        with session_scope() as db:
            moment = db.get(ViralMomentDetection, moment_id)
            assert moment.status == "FAILED"
            assert "100.0" in (moment.error or "")
    finally:
        manager_module.manager._drop_runtime(session_id)


def test_clip_moment_during_initialization_stays_retryable(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    moment_id = _detected_moment(session_id, 10.0)
    runtime = _runtime(session_id, FakeBuffer(earliest=None, latest=None, complete=False))
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with session_scope() as db:
            with pytest.raises(IncompleteBufferError) as exc:
                manager_module.manager.clip_moment(
                    db, session_id, moment_id, ClipMomentRequest()
                )
        assert "initializing" in str(exc.value).lower()
        with session_scope() as db:
            moment = db.get(ViralMomentDetection, moment_id)
            assert moment.status == "DETECTED"
            assert "initializing" in (moment.error or "").lower()
    finally:
        manager_module.manager._drop_runtime(session_id)


def test_simultaneous_clip_requests_create_one_clip(monkeypatch):
    init_db()
    session_id = _session("CONNECTED")
    moment_id = _detected_moment(session_id, 45.0)
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(25.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    runtime = _runtime(session_id, FakeBuffer(earliest=0.0, latest=100.0))
    manager_module.manager._runtimes[session_id] = runtime
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    manager_module.manager._generate_for_moment,
                    runtime,
                    moment_id,
                    mode="auto",
                    allow_partial=True,
                )
                for _ in range(2)
            ]
            ids = [future.result(timeout=30) for future in futures]
        assert ids[0] == ids[1]
        with session_scope() as db:
            clips = db.query(LiveClip).filter(LiveClip.session_id == session_id).all()
            assert len(clips) == 1
            _cancel_jobs(clips[0].project_id)
    finally:
        manager_module.manager._drop_runtime(session_id)


def test_run_requeues_pending_moments_after_capture_starts(monkeypatch):
    init_db()
    session_id = _session("RECONNECTING")
    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="hls",
        url="https://example.com/live.m3u8",
        epoch=utcnow(),
        config=manager_module.default_config(),
        status="CONNECTING",
    )
    events: list[str] = []

    class Capture:
        last_error = None

        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            events.append("capture-start")

        def stop(self):
            pass

        def discard(self):
            pass

        def latest_complete_end(self):
            return 1.0

    class Adapter:
        platform = "hls"

        def resolve(self, url):
            return StreamInfo(platform="hls", title="T", hls_url=url, chat_available=False)

    monkeypatch.setattr(manager_module, "adapter_for", lambda platform: Adapter())
    monkeypatch.setattr(manager_module, "RollingBufferManager", Capture)
    monkeypatch.setattr(manager_module.manager, "_wait_for_first_segment", lambda rt: True)
    monkeypatch.setattr(manager_module.manager, "_persist_session", lambda *args, **kwargs: None)

    def requeue(rt):
        # The worker treats a missing buffer as a failure, so requeueing must
        # happen only after capture has produced a usable buffer.
        assert rt.buffer is not None
        events.append("requeue")
        return 0

    monkeypatch.setattr(manager_module.manager, "_requeue_moments", requeue)
    monkeypatch.setattr(manager_module.manager, "_supervise", lambda rt: events.append("supervise"))

    manager_module.manager._run(runtime)

    assert events.index("capture-start") < events.index("requeue") < events.index("supervise")
    assert runtime.buffer is not None


def _moment(status: str = "PENDING") -> str:
    init_db()
    session_id = _session("CONNECTED")
    with session_scope() as db:
        moment = ViralMomentDetection(
            session_id=session_id,
            at=10.0,
            window_start=5.0,
            window_end=10.0,
            score=88.0,
            signals_json={},
            reason="Chat velocity spiked 4x.",
            status=status,
        )
        db.add(moment)
        db.flush()
        return moment.id


def _worker_runtime(session_id: str) -> manager_module._Runtime:
    runtime = manager_module._Runtime(
        session_id=session_id,
        platform="youtube",
        url="https://example.com",
        epoch=utcnow(),
        config=manager_module.default_config(),
        status="CONNECTED",
    )
    runtime.buffer = FakeBuffer(latest=100)
    return runtime


def _run_clip_worker(runtime: manager_module._Runtime, moment_id: str) -> None:
    runtime.clip_queue.put(moment_id)
    runtime.clip_queue.put(None)
    manager_module.manager._clip_worker(runtime)


def test_clip_worker_marks_pending_moment_clipped(monkeypatch):
    moment_id = _moment("PENDING")
    with session_scope() as db:
        session_id = db.get(ViralMomentDetection, moment_id).session_id
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(50.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    clip_id = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="youtube", stream_title="T", source_url="u"
    ).generate(0, 50, mode="auto")

    runtime = _worker_runtime(session_id)
    monkeypatch.setattr(
        manager_module.manager, "_generate_for_moment", lambda *args, **kwargs: clip_id
    )
    _run_clip_worker(runtime, moment_id)

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None
        assert stored.status == "CLIPPED"
        assert stored.live_clip_id == clip_id
        assert stored.error is None
        _cancel_jobs(db.get(LiveClip, clip_id).project_id)
    # A finished moment must release its cleanup protection.
    assert runtime.pending_protect is None


def test_enqueued_moment_protects_its_pre_event_range():
    moment_id = _moment("PENDING")
    with session_scope() as db:
        session_id = db.get(ViralMomentDetection, moment_id).session_id
    runtime = _worker_runtime(session_id)
    runtime.config["pre_event_sec"] = 4.0

    manager_module.manager._enqueue_moment(runtime, moment_id)
    assert runtime.pending_protect == pytest.approx(6.0)

    manager_module.manager._set_moment(moment_id, "CLIPPED")
    manager_module.manager._refresh_pending_protect(runtime)
    assert runtime.pending_protect is None


def test_clip_worker_marks_pending_moment_failed_on_timeout(monkeypatch):
    moment_id = _moment("PENDING")
    with session_scope() as db:
        session_id = db.get(ViralMomentDetection, moment_id).session_id
    runtime = _worker_runtime(session_id)

    def no_footage(*args, **kwargs):
        raise IncompleteBufferError("The post-event footage did not arrive in time.")

    monkeypatch.setattr(manager_module.manager, "_generate_for_moment", no_footage)
    _run_clip_worker(runtime, moment_id)

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None
        assert stored.status == "FAILED"
        assert "did not arrive" in (stored.error or "")


def test_clip_worker_leaves_moment_pending_on_shutdown(monkeypatch):
    moment_id = _moment("PENDING")
    with session_scope() as db:
        session_id = db.get(ViralMomentDetection, moment_id).session_id
    runtime = _worker_runtime(session_id)
    runtime.stop_event.set()

    # Returning without a status change keeps the durable row resumable by the
    # next runtime instead of failing a clip that was only interrupted.
    _run_clip_worker(runtime, moment_id)

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None and stored.status == "PENDING"


def test_clip_worker_respects_paused_auto_clip(monkeypatch):
    moment_id = _moment("PENDING")
    with session_scope() as db:
        session_id = db.get(ViralMomentDetection, moment_id).session_id
    runtime = _worker_runtime(session_id)
    runtime.auto_clip = False

    _run_clip_worker(runtime, moment_id)

    with session_scope() as db:
        stored = db.get(ViralMomentDetection, moment_id)
        assert stored is not None
        assert stored.status == "DETECTED"
        assert "manually" in (stored.error or "")


# ---------------------------------------------------------------------------
# API contract
# ---------------------------------------------------------------------------


def test_live_platforms_endpoint(client):
    response = client.get("/api/live/platforms")
    assert response.status_code == 200
    payload = response.json()
    ids = {item["id"] for item in payload["items"]}
    assert {"youtube", "twitch", "hls"} <= ids
    assert payload["ffmpeg"] is True
    assert payload["notes"]


def test_create_session_rejects_unknown_platform(client):
    response = client.post("/api/live/sessions", json={"url": "https://example.com/watch"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "LIVE_PLATFORM_UNKNOWN"


def test_create_session_rejects_private_url(client):
    response = client.post("/api/live/sessions", json={"url": "http://localhost:9000/live.m3u8"})
    assert response.status_code == 422


def test_live_clip_library_filters_and_rename(client, monkeypatch):
    init_db()
    session_id = _session("STOPPED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(15.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    clip_id = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="twitch", stream_title="Filter stream", source_url="u"
    ).generate(0, 15, mode="manual", viral_score=77.0)
    with session_scope() as db:
        _cancel_jobs(db.get(LiveClip, clip_id).project_id)
    response = client.get("/api/live/clips", params={"platform": "twitch", "search": "Filter"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] >= 1
    assert any(item["id"] == clip_id for item in payload["items"])

    response = client.patch(f"/api/live/clips/{clip_id}", json={"title": "Renamed live clip"})
    assert response.status_code == 200
    assert response.json()["title"] == "Renamed live clip"

    response = client.get(f"/api/live/clips/{clip_id}/thumbnail")
    assert response.status_code == 200

    response = client.delete(f"/api/live/clips/{clip_id}")
    assert response.status_code == 204
    assert client.get(f"/api/live/clips/{clip_id}").status_code == 404


def test_hidden_live_projects_are_excluded_from_library_and_stats(client, monkeypatch):
    init_db()
    session_id = _session("STOPPED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(10.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    clip_id = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="hls", stream_title="Hidden", source_url="u"
    ).generate(0, 10, mode="manual")
    with session_scope() as db:
        project_id = db.get(LiveClip, clip_id).project_id
        _cancel_jobs(project_id)

    projects = client.get("/api/projects", params={"limit": 200}).json()
    assert all(item["id"] != project_id for item in projects["items"])
    stats = client.get("/api/stats").json()
    assert stats["projects"] == client.get("/api/projects").json()["total"]


def test_rendered_live_clip_appears_in_exports_and_reports_render_status(client, monkeypatch, tmp_path):
    init_db()
    session_id = _session("STOPPED")
    monkeypatch.setattr(clip_generator_module, "probe_media", lambda path, **kwargs: _media(10.0))
    monkeypatch.setattr(
        clip_generator_module,
        "generate_source_thumbnail",
        lambda video, output, at_seconds=None: output.write_bytes(b"jpg") or output,
    )
    live_clip_id = LiveClipGenerator(
        session_id, FakeBuffer(latest=100), platform="twitch", stream_title="Rendered stream", source_url="u"
    ).generate(0, 10, mode="manual", viral_score=73.0)

    output = tmp_path / "live-render.mp4"
    output.write_bytes(b"mp4")
    with session_scope() as db:
        live_clip = db.get(LiveClip, live_clip_id)
        clip_id = live_clip.clip_id
        project_id = live_clip.project_id
        _cancel_jobs(project_id)
        clip = db.get(Clip, clip_id)
        clip.status = "COMPLETED"
        clip.output_path = str(output)
        clip.file_size = output.stat().st_size
        clip.out_width = 1080
        clip.out_height = 1920
        clip.render_error = None
        clip.rendered_at = utcnow()

    exports = client.get("/api/exports").json()
    export = next(item for item in exports["items"] if item["clip_id"] == clip_id)
    assert export["is_live"] is True
    assert export["project_id"] == project_id
    assert export["video_url"].startswith(f"/api/clips/{clip_id}/video?v=")

    live = client.get(f"/api/live/clips/{live_clip_id}").json()
    assert live["clip_status"] == "COMPLETED"
    assert live["render_status"] == "COMPLETED"
    assert live["render_error"] is None
    assert live["rendered_video_url"].startswith(f"/api/clips/{clip_id}/video?v=")
