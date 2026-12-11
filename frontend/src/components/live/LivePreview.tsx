import { useEffect, useMemo, useState } from "react";
import { Radio, Tv, Video } from "lucide-react";
import { fileUrl } from "../../lib/api";
import { cn } from "../../lib/format";
import { LIVE_PLATFORM_SHORT } from "../../lib/live";
import { usePlaybackReporter } from "../../lib/mediaPlayback";
import type { LivePlatform, LiveSession } from "../../lib/types";

function canPlayNativeHls(): boolean {
  if (typeof document === "undefined") return false;
  const video = document.createElement("video");
  return Boolean(
    video.canPlayType("application/vnd.apple.mpegurl") || video.canPlayType("application/x-mpegURL"),
  );
}

/**
 * Shows the live stream when the platform allows embedding. YouTube and Twitch
 * use their official players; direct HLS uses the browser's native support.
 * When neither works we fall back to the platform thumbnail — never a fake
 * player.
 */
export function LivePreview({
  session,
  className,
  compact = false,
}: {
  session: LiveSession;
  className?: string;
  compact?: boolean;
}) {
  const [nativeHls] = useState(canPlayNativeHls);
  const [failed, setFailed] = useState(false);
  const playback = usePlaybackReporter(`live-preview:${session.id}`);

  useEffect(() => {
    setFailed(false);
  }, [session.id, session.preview_url, session.preview_kind]);

  const kind = session.preview_kind;
  const platform = session.platform as LivePlatform;
  const showVideo = kind === "video" && nativeHls && session.preview_url && !failed;
  const showIframe = kind === "iframe" && session.preview_url && !failed;

  const placeholder = useMemo(
    () => (
      <div className="relative flex h-full w-full items-center justify-center overflow-hidden bg-gradient-to-br from-ink-800 via-ink-900 to-ink-950">
        {session.thumbnail_url ? (
          <img
            src={fileUrl(session.thumbnail_url)}
            alt=""
            className="absolute inset-0 h-full w-full object-cover opacity-40"
            loading="lazy"
          />
        ) : null}
        <div className="relative flex flex-col items-center gap-2 px-6 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl border border-white/10 bg-black/30 text-violet-300 backdrop-blur">
            {platform === "twitch" ? <Tv className="h-5 w-5" /> : <Video className="h-5 w-5" />}
          </div>
          <div className="text-xs font-medium text-zinc-300">
            {kind === "video" && !nativeHls
              ? "Preview unavailable in this browser"
              : "Live preview unavailable"}
          </div>
          <div className="max-w-xs text-[11px] leading-relaxed text-zinc-500">
            {kind === "video" && !nativeHls
              ? "This browser cannot play HLS natively. Capture, chat monitoring and clipping continue normally."
              : `The ${LIVE_PLATFORM_SHORT[platform] ?? "platform"} player cannot be embedded here. Capture and clipping continue normally.`}
          </div>
        </div>
      </div>
    ),
    [kind, nativeHls, platform, session.thumbnail_url],
  );

  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-2xl border border-white/[0.07] bg-black",
        compact ? "aspect-video" : "aspect-video",
        className,
      )}
    >
      {showIframe ? (
        <iframe
          key={session.preview_url}
          src={session.preview_url as string}
          title={`${session.stream_title || session.title} preview`}
          className="h-full w-full"
          allow="autoplay; encrypted-media; picture-in-picture; fullscreen"
          allowFullScreen
          referrerPolicy="strict-origin-when-cross-origin"
          onError={() => setFailed(true)}
        />
      ) : showVideo ? (
        <video
          key={session.preview_url}
          src={fileUrl(session.preview_url)}
          className="h-full w-full bg-black"
          controls
          muted
          playsInline
          preload="metadata"
          {...playback}
          onError={() => {
            playback.onError();
            setFailed(true);
          }}
        />
      ) : (
        placeholder
      )}

      <div className="pointer-events-none absolute left-3 top-3 flex items-center gap-2">
        {session.active ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-600/90 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider text-white shadow">
            <Radio className="h-3 w-3" />
            Live
          </span>
        ) : null}
        <span className="rounded-full bg-black/60 px-2.5 py-1 text-[10px] font-semibold text-zinc-200 backdrop-blur">
          {LIVE_PLATFORM_SHORT[platform] ?? platform}
        </span>
      </div>
    </div>
  );
}
