"""Generic direct-HLS adapter.

Only an explicit public ``.m3u8`` URL reaches this adapter. It validates the
manifest with ffprobe before claiming a connection. Chat is not available for a
bare HLS manifest; manual clipping still works.
"""

from __future__ import annotations

import threading
from typing import Any

from app.core.exceptions import ValidationError
from app.services.live.base import PlatformAdapter, StreamInfo
from app.services.live.resolve import (
    is_hls_url,
    preview_for,
    probe_hls_stream,
    safe_title,
    streams_from_probe,
)


def _fps(value: str | None) -> float | None:
    if not value:
        return None
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            den = float(denominator)
            return round(float(numerator) / den, 3) if den else None
        return float(value)
    except (TypeError, ValueError):
        return None


class HlsLiveAdapter(PlatformAdapter):
    platform = "hls"

    def matches(self, url: str) -> bool:
        return is_hls_url(url)

    def resolve(self, url: str, *, db: Any | None = None) -> StreamInfo:
        data = probe_hls_stream(url)
        video, audio = streams_from_probe(data)
        if video is None:
            raise ValidationError(
                "The HLS manifest has no video stream.",
                hint="Paste a manifest that contains video, not an audio-only playlist.",
                code="HLS_NO_VIDEO",
            )
        title = safe_title(str((data.get("format") or {}).get("tags", {}).get("title") or ""), "HLS stream")
        info = StreamInfo(
            platform=self.platform,
            title=title,
            hls_url=url,
            is_live=True,
            video_codec=video.get("codec_name"),
            audio_codec=(audio or {}).get("codec_name"),
            width=int(video.get("width") or 0) or None,
            height=int(video.get("height") or 0) or None,
            fps=_fps(video.get("r_frame_rate")),
            chat_available=False,
            chat_kind=None,
            chat_id=None,
            extra={"format": (data.get("format") or {}).get("format_name")},
        )
        info.preview_url, info.preview_kind = preview_for(self.platform, info, url)
        info.warnings.append(
            "Direct HLS streams do not expose chat. Use manual clipping from the live dashboard."
        )
        return info

    def create_chat(
        self,
        info: StreamInfo,
        *,
        epoch: Any,
        stop_event: threading.Event,
    ):
        return None
