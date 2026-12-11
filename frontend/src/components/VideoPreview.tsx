import { useState, type ReactNode } from "react";
import { Film, Loader2, Play } from "lucide-react";
import { cn } from "../lib/format";
import { usePlaybackReporter } from "../lib/mediaPlayback";

export function VideoPreview({
  src,
  poster,
  className,
  vertical = false,
  label,
  children,
}: {
  src: string;
  poster?: string;
  className?: string;
  vertical?: boolean;
  label?: string;
  children?: ReactNode;
}) {
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const playback = usePlaybackReporter(`video-preview:${src}`);

  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-xl border border-white/10 bg-black",
        vertical ? "aspect-[9/16]" : "aspect-video",
        className,
      )}
    >
      {failed ? (
        <div className="flex h-full flex-col items-center justify-center gap-2 p-4 text-center">
          <Film className="h-7 w-7 text-zinc-600" />
          <p className="text-xs text-zinc-500">This video could not be loaded.</p>
        </div>
      ) : (
        <>
          <video
            key={src}
            src={src}
            poster={poster}
            controls
            playsInline
            preload="metadata"
            className="h-full w-full object-contain"
            {...playback}
            onLoadedData={() => setLoading(false)}
            onError={() => {
              playback.onError();
              setLoading(false);
              setFailed(true);
            }}
          />
          {loading ? (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-ink-950/60">
              <Loader2 className="h-5 w-5 animate-spin text-violet-400" />
            </div>
          ) : null}
          {children}
        </>
      )}
      {label ? (
        <div className="pointer-events-none absolute left-2 top-2 inline-flex items-center gap-1 rounded-md bg-black/60 px-1.5 py-1 text-[9px] font-semibold uppercase tracking-wider text-white/80 backdrop-blur">
          <Play className="h-2.5 w-2.5" />
          {label}
        </div>
      ) : null}
    </div>
  );
}
