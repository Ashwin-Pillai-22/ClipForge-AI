import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { Pause, Play, RotateCcw } from "lucide-react";
import { cn, formatTimecode } from "../lib/format";
import { usePlaybackReporter } from "../lib/mediaPlayback";
import type { FacecamPlan } from "../lib/types";

type VideoFrameCapable = HTMLVideoElement & {
  requestVideoFrameCallback?: (callback: () => void) => number;
  cancelVideoFrameCallback?: (handle: number) => void;
};

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2] as const;

/**
 * Editor preview surface.
 *
 * Unrendered clips play through one <video>, cropped with CSS to the plan's
 * gameplay rectangle. When a facecam layout is active, a small canvas samples
 * the facecam region from that same element every presented frame.
 *
 * The earlier version composited the full frame into a canvas. It was correct
 * but slow: on a software-rendered browser the editor dropped to ~5 fps while a
 * native video held ~45 fps. Sampling only the small facecam patch keeps the
 * exact shared media clock while letting the browser composite the gameplay
 * natively. A rendered clip keeps the plain native player, so nothing is
 * applied twice.
 */
export function ClipPreviewStage({
  videoRef,
  mediaId,
  src,
  poster,
  objectFit,
  composed,
  plan,
  canvas,
  currentTime,
  onTime,
  children,
}: {
  videoRef: RefObject<HTMLVideoElement | null>;
  mediaId: string;
  src: string;
  poster?: string;
  objectFit: "contain" | "cover";
  composed: boolean;
  plan: FacecamPlan | null;
  canvas: { width: number; height: number };
  currentTime: number;
  onTime: (time: number, force?: boolean) => void;
  children?: ReactNode;
}) {
  const playback = usePlaybackReporter(mediaId);
  const camCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const camPaintedRef = useRef(false);
  const resumingAfterSeek = useRef(false);
  const [playing, setPlaying] = useState(false);
  const [camPainted, setCamPainted] = useState(false);
  const [duration, setDuration] = useState(0);
  const [rate, setRate] = useState(1);

  const baseCrop = plan?.base_crop ?? null;
  const facecamCrop = plan?.facecam_crop ?? null;
  const overlay = plan?.overlay ?? null;
  const planCanvas = plan?.canvas ?? canvas;
  const source = plan?.source ?? planCanvas;
  const showFacecam = Boolean(composed && plan?.layout === "gameplay_facecam" && facecamCrop && overlay);

  /**
   * Mirror the plan's crop with CSS percentages.
   *
   * The plan is authored in source pixels, so scaling the whole video relative
   * to the crop rectangle reproduces the FFmpeg crop exactly. Percentages are
   * resolved against the stage, which keeps the preview sharp at any size and
   * avoids measuring the container.
   */
  const baseStyle = useMemo(() => {
    if (!composed || !baseCrop || !source.width || !source.height) return undefined;
    if (!baseCrop.w || !baseCrop.h) return undefined;
    return {
      width: `${(source.width / baseCrop.w) * 100}%`,
      height: `${(source.height / baseCrop.h) * 100}%`,
      left: `${-(baseCrop.x / baseCrop.w) * 100}%`,
      top: `${-(baseCrop.y / baseCrop.h) * 100}%`,
      // The video is deliberately larger than the stage. Tailwind's preflight
      // caps replaced elements at 100% width, which would clamp this element and
      // hide the crop, and the UA default object-fit would letterbox it inside
      // the too-wide box. Fill is exact here: the element has the crop's aspect.
      maxWidth: "none",
      maxHeight: "none",
      objectFit: "fill" as const,
    };
  }, [composed, baseCrop, source.width, source.height]);

  const overlayStyle = useMemo(() => {
    if (!showFacecam || !overlay || !planCanvas.width || !planCanvas.height) return undefined;
    return {
      left: `${(overlay.x / planCanvas.width) * 100}%`,
      top: `${(overlay.y / planCanvas.height) * 100}%`,
      width: `${(overlay.w / planCanvas.width) * 100}%`,
      height: `${(overlay.h / planCanvas.height) * 100}%`,
    };
  }, [showFacecam, overlay, planCanvas.width, planCanvas.height]);

  // The facecam canvas is authored at the plan's overlay resolution: it is a
  // small patch, so drawing it costs far less than compositing a full frame.
  const camSize = useMemo(() => {
    if (!overlay) return { width: 2, height: 2 };
    return {
      width: Math.max(2, Math.round(overlay.w)),
      height: Math.max(2, Math.round(overlay.h)),
    };
  }, [overlay]);

  // A new source, layout or canvas starts blank: hide it until real pixels land
  // so the gameplay underneath shows through instead of a black rectangle.
  useEffect(() => {
    camPaintedRef.current = false;
    setCamPainted(false);
  }, [src, composed, plan?.layout]);

  useEffect(() => {
    const currentVideo = videoRef.current;
    const currentOutput = camCanvasRef.current;
    if (!currentVideo || !currentOutput || !showFacecam || !facecamCrop) return;
    const ctx = currentOutput.getContext("2d");
    if (!ctx) return;
    const video = currentVideo;
    const output = currentOutput;
    const crop = facecamCrop;

    let cancelled = false;
    let animationFrame: number | null = null;
    let videoFrame: number | null = null;
    let retryTimer: number | null = null;
    let presentedTimer: number | null = null;
    const frameVideo = video as VideoFrameCapable;

    function cancelLoop() {
      if (animationFrame !== null) {
        cancelAnimationFrame(animationFrame);
        animationFrame = null;
      }
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      if (presentedTimer !== null) {
        clearTimeout(presentedTimer);
        presentedTimer = null;
      }
      if (videoFrame !== null && frameVideo.cancelVideoFrameCallback) {
        frameVideo.cancelVideoFrameCallback(videoFrame);
        videoFrame = null;
      }
    }

    /**
     * Pixel probe, drawn on a staging canvas.
     *
     * Chrome accepts `drawImage` before the current frame is decoded and paints
     * black, so a fresh frame has to be verified before it is shown. The probe
     * must never read the *visible* canvas: a canvas that is read back is moved
     * to the CPU-backed path, after which every `drawImage(video)` costs a full
     * frame download (~40 ms here instead of ~0.2 ms). Staging keeps the display
     * canvas GPU-backed, so playing playback stays at the compositor's rate.
     */
    let scratch: HTMLCanvasElement | null = null;
    let scratchCtx: CanvasRenderingContext2D | null = null;

    function staging(width: number, height: number) {
      if (!scratch || !scratchCtx) {
        scratch = document.createElement("canvas");
        scratchCtx = scratch.getContext("2d", { willReadFrequently: true });
      }
      if (scratch.width !== width || scratch.height !== height) {
        scratch.width = width;
        scratch.height = height;
      }
      return scratchCtx!;
    }

    function paint(
      target: CanvasRenderingContext2D,
      width: number,
      height: number,
      sx: number,
      sy: number,
    ) {
      target.clearRect(0, 0, width, height);
      target.imageSmoothingEnabled = true;
      // Bilinear is plenty for a small preview patch and avoids the expensive
      // bicubic path, which is noticeable on software-rendered machines.
      target.imageSmoothingQuality = "low";
      target.drawImage(
        video,
        crop.x * sx,
        crop.y * sy,
        crop.w * sx,
        crop.h * sy,
        0,
        0,
        width,
        height,
      );
    }

    function hasPixels(target: CanvasRenderingContext2D, width: number, height: number) {
      try {
        const points: Array<[number, number]> = [
          [0, 0],
          [Math.floor(width / 2), Math.floor(height / 2)],
          [Math.max(0, width - 1), Math.max(0, height - 1)],
        ];
        // Any lit sample means a real frame landed. A single dark corner can be
        // a legitimate part of the shot, so one pixel is not enough evidence.
        return points.some(([x, y]) => {
          const probe = target.getImageData(x, y, 1, 1).data;
          return probe[0] + probe[1] + probe[2] > 12;
        });
      } catch {
        return true;
      }
    }

    function retry(attempt: number) {
      if (cancelled || retryTimer !== null || attempt >= 6) return;
      retryTimer = window.setTimeout(() => {
        retryTimer = null;
        draw(attempt + 1);
      }, 90);
    }

    /**
     * A paused video at t=0 can report readyState 4 without having presented a
     * decoded frame, and `drawImage` then paints pure black. Nudging the clock a
     * millisecond forces a seek, which decodes and presents frame zero before
     * the canvas is shown.
     */
    function primeFirstFrame() {
      if (camPaintedRef.current || !video.paused) return false;
      if (video.currentTime > 0.0005 || video.readyState < 2) return false;
      if (!Number.isFinite(video.duration) || video.duration <= 0.002) return false;
      video.currentTime = 0.001;
      return true;
    }

    function draw(attempt = 0) {
      if (cancelled) return;
      if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
        retry(attempt);
        return;
      }
      if (primeFirstFrame()) return;

      const sx = video.videoWidth / Math.max(1, source.width);
      const sy = video.videoHeight / Math.max(1, source.height);

      // Playing, already proven: the hot path. One draw into the visible canvas
      // and no readback at all, so the GPU path stays intact.
      if (camPaintedRef.current && !video.paused) {
        paint(ctx!, output.width, output.height, sx, sy);
        return;
      }

      // Paused, or not yet proven: stage the frame, verify it, then copy.
      // A blank staged frame leaves the previous image on screen instead of
      // replacing it with black, and the retry chain picks up the decode.
      const stage = staging(output.width, output.height);
      paint(stage, output.width, output.height, sx, sy);
      const proven = hasPixels(stage, output.width, output.height);
      if (!proven && attempt < 6) {
        retry(attempt);
        return;
      }

      ctx!.clearRect(0, 0, output.width, output.height);
      ctx!.drawImage(scratch!, 0, 0);
      if (!camPaintedRef.current) {
        camPaintedRef.current = true;
        setCamPainted(true);
      }
    }

    /**
     * `seeked` fires before the decoded frame reaches the compositor, so
     * drawing there samples the previous (or a blank) frame. A video frame
     * callback fires only once a new frame is presented, including while
     * paused, which is exactly what a scrub needs.
     */
    function drawWhenPresented() {
      if (cancelled) return;
      if (typeof frameVideo.requestVideoFrameCallback !== "function") {
        draw();
        return;
      }
      if (videoFrame !== null) {
        frameVideo.cancelVideoFrameCallback?.(videoFrame);
        videoFrame = null;
      }
      if (presentedTimer !== null) {
        clearTimeout(presentedTimer);
        presentedTimer = null;
      }
      videoFrame = frameVideo.requestVideoFrameCallback(() => {
        videoFrame = null;
        if (presentedTimer !== null) {
          clearTimeout(presentedTimer);
          presentedTimer = null;
        }
        if (!cancelled) draw();
      });
      // Safety net: if the compositor never reports a frame (some software
      // decoders do not for small seeks), fall back to a probed draw. The probe
      // retries instead of committing a black overlay.
      presentedTimer = window.setTimeout(() => {
        presentedTimer = null;
        draw();
      }, 180);
    }

    function schedule() {
      if (cancelled) return;
      if (typeof frameVideo.requestVideoFrameCallback === "function") {
        videoFrame = frameVideo.requestVideoFrameCallback(() => {
          videoFrame = null;
          draw();
          if (!video.paused && !video.ended) schedule();
        });
        return;
      }
      animationFrame = requestAnimationFrame(() => {
        animationFrame = null;
        draw();
        if (!video.paused && !video.ended) schedule();
      });
    }

    function start() {
      cancelLoop();
      draw();
      if (!video.paused && !video.ended) schedule();
    }

    const onPaint = () => draw();
    // Seeking is the one case where the presented frame lags the event, so it
    // waits for the compositor instead of sampling a half-decoded frame.
    const onSeek = () => {
      if (video.paused) drawWhenPresented();
      else draw();
    };
    // A paused timeupdate still precedes the new frame; the seek handler already
    // redraws when that frame is presented, so only sample it during playback.
    const onTimeUpdate = () => {
      if (!video.paused) draw();
    };

    video.addEventListener("loadeddata", onPaint);
    video.addEventListener("canplay", onPaint);
    video.addEventListener("seeked", onSeek);
    video.addEventListener("seeking", onSeek);
    video.addEventListener("timeupdate", onTimeUpdate);
    video.addEventListener("playing", onPaint);
    video.addEventListener("pause", onPaint);
    video.addEventListener("ended", onPaint);
    video.addEventListener("play", start);
    start();

    return () => {
      cancelled = true;
      cancelLoop();
      video.removeEventListener("loadeddata", onPaint);
      video.removeEventListener("canplay", onPaint);
      video.removeEventListener("seeked", onSeek);
      video.removeEventListener("seeking", onSeek);
      video.removeEventListener("timeupdate", onTimeUpdate);
      video.removeEventListener("playing", onPaint);
      video.removeEventListener("pause", onPaint);
      video.removeEventListener("ended", onPaint);
      video.removeEventListener("play", start);
    };
  }, [videoRef, showFacecam, facecamCrop, source.width, source.height]);

  const updateDuration = () => {
    const video = videoRef.current;
    setDuration(video && Number.isFinite(video.duration) ? video.duration : 0);
  };

  const togglePlay = () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      if (video.ended) video.currentTime = 0;
      void video.play().catch(() => undefined);
    } else {
      video.pause();
    }
  };

  const seekTo = (time: number) => {
    const video = videoRef.current;
    if (!video) return;
    const max = Number.isFinite(video.duration) ? video.duration : Math.max(0, duration);
    video.currentTime = Math.max(0, Math.min(time, max));
    onTime(video.currentTime, true);
  };

  const stop = () => {
    const video = videoRef.current;
    if (!video) return;
    video.pause();
    video.currentTime = 0;
    onTime(0, true);
  };

  const changeRate = (value: number) => {
    const video = videoRef.current;
    if (video) video.playbackRate = value;
    setRate(value);
  };

  const maxTime = Math.max(0.1, duration);

  return (
    <div className="relative h-full w-full overflow-hidden bg-black">
      <video
        ref={videoRef}
        key={src}
        src={src}
        poster={poster}
        controls={!composed}
        controlsList="nofullscreen"
        playsInline
        preload="metadata"
        className={cn(
          composed ? "absolute" : "h-full w-full",
          !composed && (objectFit === "contain" ? "object-contain" : "object-cover"),
        )}
        style={composed ? baseStyle : undefined}
        onClick={composed ? togglePlay : undefined}
        onDoubleClick={(event) => event.preventDefault()}
        {...playback}
        onPlay={() => {
          playback.onPlay();
          setPlaying(true);
        }}
        onPlaying={playback.onPlaying}
        onPause={() => {
          playback.onPause();
          setPlaying(false);
        }}
        onRateChange={() => {
          const video = videoRef.current;
          if (video) setRate(video.playbackRate);
        }}
        onTimeUpdate={(event) => onTime(event.currentTarget.currentTime)}
        onSeeked={(event) => onTime(event.currentTarget.currentTime, true)}
        onLoadedMetadata={updateDuration}
        onDurationChange={updateDuration}
        onEnded={(event) => {
          playback.onEnded();
          setPlaying(false);
          onTime(event.currentTarget.currentTime, true);
        }}
        onEmptied={playback.onEmptied}
        onAbort={playback.onAbort}
        onError={playback.onError}
      />

      {showFacecam && overlayStyle ? (
        <div
          className="pointer-events-none absolute overflow-hidden bg-black"
          style={overlayStyle}
          aria-hidden="true"
        >
          <canvas
            ref={camCanvasRef}
            width={camSize.width}
            height={camSize.height}
            className={cn(
              "h-full w-full transition-opacity duration-150",
              camPainted ? "opacity-100" : "opacity-0",
            )}
          />
        </div>
      ) : null}

      {children}

      {composed ? (
        <div className="absolute inset-x-0 bottom-0 z-30 bg-gradient-to-t from-black/90 via-black/55 to-transparent px-2 pb-2 pt-7">
          <input
            type="range"
            aria-label="Seek preview"
            min={0}
            max={maxTime}
            step={0.01}
            value={Math.min(Math.max(0, currentTime), maxTime)}
            onChange={(event) => seekTo(Number(event.target.value))}
            onPointerDown={() => {
              const video = videoRef.current;
              resumingAfterSeek.current = Boolean(video && !video.paused);
              video?.pause();
            }}
            onPointerUp={() => {
              const video = videoRef.current;
              if (video && resumingAfterSeek.current) void video.play().catch(() => undefined);
              resumingAfterSeek.current = false;
            }}
            onPointerCancel={() => {
              resumingAfterSeek.current = false;
            }}
            className="h-1 w-full cursor-pointer accent-violet-500"
          />
          <div className="mt-1 flex items-center gap-1.5 text-[9px] font-medium text-zinc-200">
            <button
              type="button"
              aria-label={playing ? "Pause" : "Play"}
              onClick={togglePlay}
              className="flex h-6 w-6 items-center justify-center rounded-md bg-white/10 transition hover:bg-white/20"
            >
              {playing ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
            </button>
            <button
              type="button"
              aria-label="Stop and rewind"
              onClick={stop}
              className="flex h-6 w-6 items-center justify-center rounded-md bg-white/10 transition hover:bg-white/20"
            >
              <RotateCcw className="h-3 w-3" />
            </button>
            <span className="font-mono tabular-nums text-zinc-300">
              {formatTimecode(currentTime)} / {formatTimecode(duration)}
            </span>
            <select
              aria-label="Playback speed"
              value={rate}
              onChange={(event) => changeRate(Number(event.target.value))}
              className="ml-auto h-6 rounded-md border border-white/10 bg-black/70 px-1 text-[9px] text-zinc-200 outline-none"
            >
              {SPEEDS.map((speed) => (
                <option key={speed} value={speed}>
                  {speed}×
                </option>
              ))}
            </select>
          </div>
        </div>
      ) : null}
    </div>
  );
}
