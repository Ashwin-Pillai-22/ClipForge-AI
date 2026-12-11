"""Regression tests for smooth, cache-friendly media playback."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.requests import Request

from app.api.files import _iter_file, stream_file
from app.services import export_manager
from app.services.export_manager import preview_signature


def request_with(headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/media",
            "raw_path": b"/media",
            "query_string": b"",
            "headers": raw_headers,
            "server": ("testserver", 80),
            "client": ("testclient", 1234),
            "scheme": "http",
        }
    )


def test_stream_file_supports_validated_ranges_and_conditional_requests(tmp_path: Path) -> None:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"0123456789abcdef")

    full = stream_file(request_with(), path, media_type="video/mp4")
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-length"] == "16"
    etag = full.headers["etag"]
    assert etag
    assert full.headers["last-modified"]

    ranged = stream_file(
        request_with({"range": "bytes=2-5", "if-range": etag}),
        path,
        media_type="video/mp4",
    )
    assert ranged.status_code == 206
    assert ranged.headers["content-range"] == "bytes 2-5/16"
    assert ranged.headers["content-length"] == "4"
    assert ranged.headers["etag"] == etag
    assert b"".join(_iter_file(path, 2, 4)) == b"2345"

    # A stale If-Range validator must fall back to the full representation.
    stale = stream_file(
        request_with({"range": "bytes=2-5", "if-range": '"stale"'}),
        path,
        media_type="video/mp4",
    )
    assert stale.status_code == 200
    assert stale.headers["content-length"] == "16"

    not_modified = stream_file(
        request_with({"if-none-match": etag}),
        path,
        media_type="video/mp4",
    )
    assert not_modified.status_code == 304

    unsatisfiable = stream_file(
        request_with({"range": "bytes=20-30"}),
        path,
        media_type="video/mp4",
    )
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-range"] == "bytes */16"


def test_preview_signature_tracks_bounds_source_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source bytes")
    output = tmp_path / "preview.mp4"
    output.write_bytes(b"0" * 5000)

    signature = preview_signature(source, 1.0, 4.0)
    assert signature != preview_signature(source, 2.0, 4.0)

    source.write_bytes(b"different source bytes")
    assert signature != preview_signature(source, 1.0, 4.0)

    monkeypatch.setattr(export_manager.settings, "preview_max_width", 360)
    assert signature != preview_signature(source, 1.0, 4.0)


def test_build_preview_reuses_only_matching_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import process

    source = tmp_path / "source.mp4"
    source.write_bytes(b"source bytes")
    output = tmp_path / "preview.mp4"
    output.write_bytes(b"0" * 5000)
    meta = output.with_suffix(".meta")
    meta.write_text(preview_signature(source, 1.0, 4.0), encoding="utf-8")

    def fail_if_transcode(*_args: object, **_kwargs: object):
        pytest.fail("A matching preview cache must not trigger FFmpeg")

    monkeypatch.setattr(process, "run_command", fail_if_transcode)
    assert export_manager.build_preview(source, output, 1.0, 4.0, "clip-1") == output

    meta.write_text("stale", encoding="utf-8")

    class FailedCommand:
        returncode = 1
        stderr_tail = "expected transcode"

    monkeypatch.setattr(process, "run_command", lambda *_args, **_kwargs: FailedCommand())
    with pytest.raises(ValueError, match="expected transcode"):
        export_manager.build_preview(source, output, 1.0, 4.0, "clip-1")
