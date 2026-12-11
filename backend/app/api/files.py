"""File streaming with HTTP Range support (needed for video seeking)."""

from __future__ import annotations

import mimetypes
import re
from datetime import datetime, timezone
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, Response, StreamingResponse

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
CHUNK_SIZE = 1024 * 256


def _iter_file(path: Path, start: int, length: int):
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _cache_headers(path: Path, stat_result: object) -> tuple[str, float, dict[str, str]]:
    """Return a stable validator pair plus the shared media headers.

    Range responses need the same ETag/Last-Modified values as the initial 200
    response. Without them the browser cannot send a valid ``If-Range`` and may
    re-download a file after a small edit instead of seeking in its cache.
    """

    mtime = float(stat_result.st_mtime)  # type: ignore[attr-defined]
    mtime_ns = int(stat_result.st_mtime_ns)  # type: ignore[attr-defined]
    size = int(stat_result.st_size)  # type: ignore[attr-defined]
    etag = f'"{mtime_ns:x}-{size:x}"'
    last_modified = formatdate(mtime, usegmt=True)
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=60, must-revalidate",
        "ETag": etag,
        "Last-Modified": last_modified,
    }
    return etag, mtime, headers


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    return any(
        value.strip() in (etag, f"W/{etag}", "*")
        for value in header.split(",")
    )


def _http_date(header: str | None) -> datetime | None:
    if not header:
        return None
    try:
        value = parsedate_to_datetime(header)
    except (TypeError, ValueError, OverflowError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _not_modified(request: Request, etag: str, mtime: float) -> bool:
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return True
    since = _http_date(request.headers.get("if-modified-since"))
    return since is not None and mtime <= since.timestamp()


def _if_range_matches(header: str | None, etag: str, mtime: float) -> bool:
    """RFC 9110 If-Range: only strong validators may authorize a 206."""

    if not header:
        return True
    value = header.strip()
    if value.startswith("W/"):
        return False
    if value in (etag, "*"):
        return True
    since = _http_date(value)
    return since is not None and mtime <= since.timestamp()


def stream_file(
    request: Request,
    path: Path,
    *,
    media_type: str | None = None,
    filename: str | None = None,
    inline: bool = True,
) -> Response:
    if not path.exists() or not path.is_file():
        return Response(status_code=404, content=b"File not found")

    try:
        stat_result = path.stat()
    except OSError:
        return Response(status_code=404, content=b"File not found")

    file_size = int(stat_result.st_size)
    content_type = media_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    etag, mtime, headers = _cache_headers(path, stat_result)
    if filename:
        disposition = "inline" if inline else "attachment"
        headers["Content-Disposition"] = f'{disposition}; filename="{filename}"'

    if _not_modified(request, etag, mtime):
        return Response(status_code=304, headers=headers)

    range_header = request.headers.get("range")
    if range_header and _if_range_matches(request.headers.get("if-range"), etag, mtime):
        match = RANGE_RE.match(range_header.strip())
        if match:
            start_raw, end_raw = match.groups()
            if start_raw:
                start = int(start_raw)
                end = int(end_raw) if end_raw else file_size - 1
            else:
                # suffix range: bytes=-500
                length = int(end_raw or 0)
                start = max(0, file_size - length)
                end = file_size - 1
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                return Response(
                    status_code=416,
                    headers={**headers, "Content-Range": f"bytes */{file_size}"},
                )
            length = end - start + 1
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            headers["Content-Length"] = str(length)
            return StreamingResponse(
                _iter_file(path, start, length),
                status_code=206,
                media_type=content_type,
                headers=headers,
            )

    headers["Content-Length"] = str(file_size)
    return FileResponse(path, media_type=content_type, headers=headers)
