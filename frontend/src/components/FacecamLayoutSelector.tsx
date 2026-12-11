import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Camera, Check, Crosshair, Move, RefreshCw, User } from "lucide-react";
import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn } from "../lib/format";
import {
  DEFAULT_MANUAL_REGION,
  FACECAM_LAYOUT_META,
  canvasForAspect,
  computePlans,
  defaultPosition,
  regionFromDrag,
  resolveFacecamSelection,
  type FacecamCardLayout,
} from "../lib/facecam";
import { queryKeys, useProjectFacecam } from "../lib/queries";
import type {
  AspectRatio,
  FacecamDetection,
  FacecamPlan,
  FacecamPosition,
  FacecamRegion,
  FacecamSelection,
  FacecamSelectionUpdate,
  RenderSettings,
} from "../lib/types";
import { Alert, Badge, Button, Card, SegmentedControl, Slider, Spinner } from "./ui";
import { useToast } from "./Toasts";

/* -------------------------------------------------------------------------- */
/* Helpers                                                                     */
/* -------------------------------------------------------------------------- */

const COMPOSITION_LABEL: Record<string, string> = {
  gameplay_facecam: "Facecam detected",
  gameplay_only: "No face cam detected",
  facecam_only: "Facecam only",
  multi_region: "Multiple faces",
  unknown: "Detection unavailable",
};

const CARD_LAYOUTS: FacecamCardLayout[] = ["gameplay_facecam", "gameplay_only", "facecam_only"];

const POSITION_OPTIONS: Array<{ value: FacecamPosition; label: string }> = [
  { value: "auto", label: "Auto" },
  { value: "top-left", label: "TL" },
  { value: "top-right", label: "TR" },
  { value: "bottom-left", label: "BL" },
  { value: "bottom-right", label: "BR" },
  { value: "custom", label: "Custom" },
];

const ASPECT_OPTIONS: Array<{ value: AspectRatio; label: string }> = [
  { value: "9:16", label: "9:16" },
  { value: "16:9", label: "16:9" },
  { value: "1:1", label: "1:1" },
];

function clamp01(value: number) {
  return Math.max(0, Math.min(1, value));
}

function even(value: number) {
  return Math.max(2, Math.round(value / 2) * 2);
}

function previewDims(canvas: { width: number; height: number }) {
  const aspect = canvas.width / Math.max(1, canvas.height);
  const width = aspect < 0.8 ? 270 : aspect < 1.25 ? 360 : 480;
  return { width, height: even(width / Math.max(0.2, aspect)) };
}

function compositionTone(detection: FacecamDetection): "emerald" | "amber" | "slate" {
  if (detection.detected) return "emerald";
  return detection.composition === "unknown" ? "amber" : "slate";
}

/* -------------------------------------------------------------------------- */
/* Source frame                                                                */
/* -------------------------------------------------------------------------- */

/**
 * Decode a single representative frame into an offscreen canvas.
 *
 * The processing worker already extracts a source thumbnail. Using that small
 * JPEG instead of a hidden <video preload="auto"> avoids downloading and
 * seeking through the full source every time the facecam panel mounts. Every
 * preview card still shares this one canvas, so dragging a region never
 * triggers another decode.
 */
function useSourceFrame(frameUrl: string | undefined) {
  const [frame, setFrame] = useState<HTMLCanvasElement | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    if (!frameUrl) {
      setFrame(null);
      setStatus("error");
      return;
    }

    let cancelled = false;
    const image = new Image();
    image.crossOrigin = "anonymous";
    image.decoding = "async";
    setStatus("loading");

    function cleanup() {
      image.onload = null;
      image.onerror = null;
    }

    function fail() {
      if (cancelled) return;
      setStatus("error");
      cleanup();
    }

    function capture() {
      if (cancelled) return;
      const width = image.naturalWidth;
      const height = image.naturalHeight;
      if (!width || !height) {
        fail();
        return;
      }
      const scale = Math.min(1, 960 / width);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(2, Math.round(width * scale));
      canvas.height = Math.max(2, Math.round(height * scale));
      const ctx = canvas.getContext("2d");
      if (!ctx) {
        fail();
        return;
      }
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      setFrame(canvas);
      setStatus("ready");
      cleanup();
    }

    image.onload = () => {
      if (cancelled) return;
      if (typeof image.decode === "function") {
        void image.decode().then(capture).catch(fail);
      } else {
        capture();
      }
    };
    image.onerror = fail;
    image.src = frameUrl;

    return () => {
      cancelled = true;
      cleanup();
    };
  }, [frameUrl]);

  return { frame, status };
}

function useCanvas(
  draw: (ctx: CanvasRenderingContext2D, canvas: HTMLCanvasElement) => void,
  deps: unknown[],
) {
  const ref = useRef<HTMLCanvasElement | null>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    draw(ctx, canvas);
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  return ref;
}

/* -------------------------------------------------------------------------- */
/* Canvas drawing                                                              */
/* -------------------------------------------------------------------------- */

function drawPlanPreview(
  ctx: CanvasRenderingContext2D,
  element: HTMLCanvasElement,
  frame: HTMLCanvasElement | null,
  plan: FacecamPlan | null | undefined,
  canvas: { width: number; height: number },
  emptyLabel: string,
) {
  const width = element.width;
  const height = element.height;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#070910";
  ctx.fillRect(0, 0, width, height);

  if (!frame || !plan?.available || !plan.base_crop) {
    ctx.fillStyle = "rgba(255,255,255,0.38)";
    ctx.font = "600 11px ui-sans-serif, system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(emptyLabel, width / 2, height / 2);
    return;
  }

  const source = plan.source ?? { width: frame.width, height: frame.height };
  const fx = frame.width / Math.max(1, source.width);
  const fy = frame.height / Math.max(1, source.height);
  const base = plan.base_crop;

  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(
    frame,
    base.x * fx,
    base.y * fy,
    base.w * fx,
    base.h * fy,
    0,
    0,
    width,
    height,
  );

  if (plan.facecam_crop && plan.overlay) {
    const cam = plan.facecam_crop;
    const overlay = plan.overlay;
    const sx = width / Math.max(1, canvas.width);
    const sy = height / Math.max(1, canvas.height);
    ctx.drawImage(
      frame,
      cam.x * fx,
      cam.y * fy,
      cam.w * fx,
      cam.h * fy,
      overlay.x * sx,
      overlay.y * sy,
      overlay.w * sx,
      overlay.h * sy,
    );
    ctx.strokeStyle = "rgba(255,255,255,0.5)";
    ctx.lineWidth = 1.5;
    ctx.strokeRect(
      overlay.x * sx + 0.75,
      overlay.y * sy + 0.75,
      Math.max(0, overlay.w * sx - 1.5),
      Math.max(0, overlay.h * sy - 1.5),
    );
  }
}

function drawRegion(
  ctx: CanvasRenderingContext2D,
  element: HTMLCanvasElement,
  frame: HTMLCanvasElement | null,
  region: FacecamRegion | null,
) {
  const width = element.width;
  const height = element.height;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#070910";
  ctx.fillRect(0, 0, width, height);

  if (frame) {
    ctx.drawImage(frame, 0, 0, width, height);
  } else {
    ctx.fillStyle = "rgba(255,255,255,0.35)";
    ctx.font = "600 11px ui-sans-serif, system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("Source preview unavailable", width / 2, height / 2);
  }

  if (!region) return;

  const x = region.x * width;
  const y = region.y * height;
  const w = Math.max(1, region.w * width);
  const h = Math.max(1, region.h * height);

  ctx.fillStyle = "rgba(3,5,12,0.62)";
  ctx.fillRect(0, 0, width, y);
  ctx.fillRect(0, y + h, width, Math.max(0, height - y - h));
  ctx.fillRect(0, y, x, h);
  ctx.fillRect(x + w, y, Math.max(0, width - x - w), h);

  ctx.strokeStyle = "#a78bfa";
  ctx.lineWidth = 2;
  ctx.strokeRect(x + 1, y + 1, Math.max(0, w - 2), Math.max(0, h - 2));

  const handle = 7;
  for (const [hx, hy] of [
    [x, y],
    [x + w, y],
    [x, y + h],
    [x + w, y + h],
  ]) {
    ctx.fillStyle = "#a78bfa";
    ctx.fillRect(hx - handle / 2, hy - handle / 2, handle, handle);
  }

  ctx.fillStyle = "rgba(3,5,12,0.78)";
  const label = "Facecam";
  ctx.font = "600 10px ui-sans-serif, system-ui, sans-serif";
  const labelWidth = ctx.measureText(label).width + 10;
  ctx.fillRect(x + 4, y + 4, labelWidth, 16);
  ctx.fillStyle = "#ddd6fe";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillText(label, x + 9, y + 12);
}

/* -------------------------------------------------------------------------- */
/* Preview cards                                                               */
/* -------------------------------------------------------------------------- */

function SinglePreview({
  frame,
  plan,
  canvas,
  emptyLabel,
}: {
  frame: HTMLCanvasElement | null;
  plan: FacecamPlan | null | undefined;
  canvas: { width: number; height: number };
  emptyLabel: string;
}) {
  const dims = useMemo(() => previewDims(canvas), [canvas.width, canvas.height]);
  const ref = useCanvas(
    (ctx, element) => drawPlanPreview(ctx, element, frame, plan, canvas, emptyLabel),
    [frame, plan, canvas.width, canvas.height, emptyLabel],
  );
  return <canvas ref={ref} width={dims.width} height={dims.height} className="block h-auto w-full" />;
}

function LayoutPreviewCard({
  layout,
  plan,
  frame,
  canvas,
  selected,
  disabled,
  onSelect,
  onCustom,
}: {
  layout: FacecamCardLayout;
  plan: FacecamPlan;
  frame: HTMLCanvasElement | null;
  canvas: { width: number; height: number };
  selected: boolean;
  disabled?: boolean;
  onSelect: () => void;
  onCustom?: (custom: { x: number; y: number }) => void;
}) {
  const dims = useMemo(() => previewDims(canvas), [canvas.width, canvas.height]);
  const canvasRef = useCanvas(
    (ctx, element) =>
      drawPlanPreview(ctx, element, frame, plan, canvas, "Select a source region"),
    [frame, plan, canvas.width, canvas.height],
  );
  const dragRef = useRef<{ dx: number; dy: number } | null>(null);
  const meta = FACECAM_LAYOUT_META[layout];
  const unavailable = !plan.available || !plan.base_crop;
  const canDrag = layout === "gameplay_facecam" && !unavailable && Boolean(onCustom);

  const point = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return {
      x: ((event.clientX - rect.left) / Math.max(1, rect.width)) * canvas.width,
      y: ((event.clientY - rect.top) / Math.max(1, rect.height)) * canvas.height,
    };
  };

  return (
    <div
      className={cn(
        "rounded-xl border p-2 transition",
        selected
          ? "border-violet-500/60 bg-violet-500/[0.07]"
          : "border-white/[0.07] bg-ink-900/40 hover:border-white/15",
        disabled && "opacity-50",
      )}
    >
      <button
        type="button"
        onClick={onSelect}
        disabled={disabled || unavailable}
        className="relative block w-full overflow-hidden rounded-lg bg-black disabled:cursor-not-allowed"
      >
        <canvas
          ref={canvasRef}
          width={dims.width}
          height={dims.height}
          className={cn("block h-auto w-full", canDrag && "cursor-move touch-none")}
          onPointerDown={
            canDrag
              ? (event) => {
                  onSelect();
                  const current = point(event);
                  const overlay = plan.overlay;
                  if (!overlay) return;
                  dragRef.current = { dx: current.x - overlay.x, dy: current.y - overlay.y };
                  event.currentTarget.setPointerCapture(event.pointerId);
                  event.preventDefault();
                }
              : undefined
          }
          onPointerMove={
            canDrag
              ? (event) => {
                  const drag = dragRef.current;
                  const overlay = plan.overlay;
                  if (!drag || !overlay) return;
                  const current = point(event);
                  const maxX = (canvas.width - overlay.w) / Math.max(1, canvas.width);
                  const maxY = (canvas.height - overlay.h) / Math.max(1, canvas.height);
                  onCustom?.({
                    x: Math.min(clamp01((current.x - drag.dx) / canvas.width), maxX),
                    y: Math.min(clamp01((current.y - drag.dy) / canvas.height), maxY),
                  });
                }
              : undefined
          }
          onPointerUp={
            canDrag
              ? (event) => {
                  dragRef.current = null;
                  try {
                    event.currentTarget.releasePointerCapture(event.pointerId);
                  } catch {
                    /* ignore */
                  }
                }
              : undefined
          }
          onPointerCancel={canDrag ? () => (dragRef.current = null) : undefined}
        />
        {selected ? (
          <span className="absolute right-2 top-2 flex h-5 w-5 items-center justify-center rounded-full bg-violet-600 text-white shadow">
            <Check className="h-3 w-3" />
          </span>
        ) : null}
        {unavailable ? (
          <span className="absolute inset-0 flex items-center justify-center bg-ink-950/60 px-3 text-center text-[10px] font-medium text-zinc-400">
            Select a source region
          </span>
        ) : null}
      </button>
      <div className="mt-2 px-0.5 text-left">
        <div className="flex items-center gap-1.5 text-[11px] font-semibold text-zinc-200">
          {layout === "gameplay_only" ? (
            <Move className="h-3 w-3 text-violet-300" />
          ) : layout === "facecam_only" ? (
            <User className="h-3 w-3 text-violet-300" />
          ) : (
            <Camera className="h-3 w-3 text-violet-300" />
          )}
          {meta.label}
        </div>
        <p className="mt-0.5 text-[10px] leading-relaxed text-zinc-500">{meta.description}</p>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Region picker                                                               */
/* -------------------------------------------------------------------------- */

function RegionPicker({
  frame,
  source,
  region,
  disabled,
  onChange,
}: {
  frame: HTMLCanvasElement | null;
  source: { width: number; height: number };
  region: FacecamRegion | null;
  disabled?: boolean;
  onChange: (region: FacecamRegion) => void;
}) {
  const dims = useMemo(() => {
    const aspect = Math.max(0.2, source.width / Math.max(1, source.height));
    let width = 420;
    let height = width / aspect;
    if (height > 420) {
      height = 420;
      width = height * aspect;
    }
    return { width: even(width), height: even(height) };
  }, [source.width, source.height]);

  const [start, setStart] = useState<{ x: number; y: number } | null>(null);
  const [current, setCurrent] = useState<{ x: number; y: number } | null>(null);
  const draft = start && current ? regionFromDrag(start, current) : region;

  const canvasRef = useCanvas(
    (ctx, element) => drawRegion(ctx, element, frame, draft),
    [frame, dims.width, dims.height, draft?.x, draft?.y, draft?.w, draft?.h],
  );

  const point = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return {
      x: clamp01((event.clientX - rect.left) / Math.max(1, rect.width)),
      y: clamp01((event.clientY - rect.top) / Math.max(1, rect.height)),
    };
  };

  return (
    <div className="space-y-2">
      <canvas
        ref={canvasRef}
        width={dims.width}
        height={dims.height}
        className={cn(
          "block w-full rounded-lg border border-white/10 bg-black",
          disabled ? "cursor-not-allowed opacity-60" : "cursor-crosshair touch-none",
        )}
        onPointerDown={
          disabled
            ? undefined
            : (event) => {
                const next = point(event);
                setStart(next);
                setCurrent(next);
                event.currentTarget.setPointerCapture(event.pointerId);
                event.preventDefault();
              }
        }
        onPointerMove={
          disabled || !start
            ? undefined
            : (event) => {
                setCurrent(point(event));
              }
        }
        onPointerUp={
          disabled || !start
            ? undefined
            : (event) => {
                const end = point(event);
                const next = regionFromDrag(start, end);
                setStart(null);
                setCurrent(null);
                try {
                  event.currentTarget.releasePointerCapture(event.pointerId);
                } catch {
                  /* ignore */
                }
                if (next.w >= 0.03 && next.h >= 0.03) onChange(next);
              }
        }
        onPointerCancel={() => {
          setStart(null);
          setCurrent(null);
        }}
      />
      <p className="text-[10px] leading-relaxed text-zinc-500">
        Drag directly on the frame to select the facecam panel. The gameplay crop updates immediately.
      </p>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Controls                                                                    */
/* -------------------------------------------------------------------------- */

function PositionPicker({
  value,
  custom,
  onChange,
}: {
  value: FacecamPosition;
  custom: { x: number; y: number } | null;
  onChange: (position: FacecamPosition, custom?: { x: number; y: number } | null) => void;
}) {
  return (
    <div>
      <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
        Overlay position
      </div>
      <div className="grid grid-cols-3 gap-1.5">
        {POSITION_OPTIONS.map((option) => {
          const active = value === option.value;
          return (
            <button
              key={option.value}
              type="button"
              onClick={() =>
                onChange(
                  option.value,
                  option.value === "custom" ? (custom ?? { x: 0.05, y: 0.05 }) : null,
                )
              }
              className={cn(
                "rounded-lg border px-2 py-1.5 text-[10px] font-medium transition",
                active
                  ? "border-violet-500/60 bg-violet-600 text-white"
                  : "border-white/10 bg-ink-900/70 text-zinc-400 hover:text-white",
              )}
            >
              {option.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Selector                                                                    */
/* -------------------------------------------------------------------------- */

export interface FacecamLayoutSelectorProps {
  detection: FacecamDetection;
  selection: FacecamSelection;
  canvas: { width: number; height: number };
  source: { width: number; height: number };
  frameUrl?: string;
  aspectRatio?: AspectRatio;
  onChange: (patch: FacecamSelectionUpdate) => void;
  onAspectChange?: (aspect: AspectRatio) => void;
  onRedetect?: () => void;
  redetecting?: boolean;
  saving?: boolean;
  compact?: boolean;
  disabled?: boolean;
}

export function FacecamLayoutSelector({
  detection,
  selection,
  canvas,
  source,
  frameUrl,
  aspectRatio,
  onChange,
  onAspectChange,
  onRedetect,
  redetecting = false,
  saving = false,
  compact = false,
  disabled = false,
}: FacecamLayoutSelectorProps) {
  const { frame, status } = useSourceFrame(frameUrl);
  const resolvedPosition =
    selection.position === "auto" ? defaultPosition(selection.region) : selection.position;

  const plans = useMemo(
    () =>
      computePlans({
        sourceWidth: source.width,
        sourceHeight: source.height,
        region: selection.region,
        canvasWidth: canvas.width,
        canvasHeight: canvas.height,
        position: resolvedPosition,
        scale: selection.scale,
        custom: selection.custom,
      }),
    [
      source.width,
      source.height,
      selection.region,
      canvas.width,
      canvas.height,
      resolvedPosition,
      selection.scale,
      selection.custom,
    ],
  );

  const activeLayout: FacecamCardLayout = CARD_LAYOUTS.includes(selection.layout as FacecamCardLayout)
    ? (selection.layout as FacecamCardLayout)
    : selection.region
      ? "gameplay_facecam"
      : "gameplay_only";
  const activePlan = plans[activeLayout];
  const hasRegion = Boolean(selection.region);
  const overlayNormalized = activePlan.overlay?.normalized ?? null;

  const selectLayout = (layout: FacecamCardLayout) => {
    if (!hasRegion) return;
    onChange({ layout });
  };

  const setCustom = (custom: { x: number; y: number }) => {
    onChange({ position: "custom", custom });
  };

  const resetToDetected = () => {
    const region = detection.region;
    if (!region) return;
    onChange({
      layout: detection.composition === "facecam_only" ? "facecam_only" : "gameplay_facecam",
      region,
      position: defaultPosition(region),
      scale: 1,
      custom: null,
    });
  };

  const header = (
    <div className="flex flex-wrap items-center gap-2">
      <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-violet-500/25 bg-violet-500/10 text-violet-300">
        <Camera className="h-3.5 w-3.5" />
      </div>
      <span className="font-display text-sm font-semibold text-white">Facecam layout</span>
      <Badge tone={compositionTone(detection)} dot>
        {COMPOSITION_LABEL[detection.composition] ?? detection.composition}
      </Badge>
      {detection.detected ? (
        <span className="text-[10px] text-zinc-500">
          {Math.round(detection.confidence * 100)}% confidence ·{" "}
          {Math.round(detection.detection_rate * 100)}% of frames
        </span>
      ) : null}
      {saving ? <span className="text-[10px] font-medium text-amber-300">Saving…</span> : null}
      <div className="ml-auto flex items-center gap-2">
        {onAspectChange && aspectRatio && !compact ? (
          <SegmentedControl options={ASPECT_OPTIONS} value={aspectRatio} onChange={onAspectChange} />
        ) : null}
        {onRedetect ? (
          <Button
            size="sm"
            variant="ghost"
            icon={<RefreshCw className={cn("h-3.5 w-3.5", redetecting && "animate-spin")} />}
            loading={redetecting}
            onClick={onRedetect}
          >
            Re-scan
          </Button>
        ) : null}
      </div>
    </div>
  );

  const manualRegionButton = (
    <Button
      size="sm"
      variant="outline"
      icon={<Crosshair className="h-3.5 w-3.5" />}
      onClick={() =>
        onChange({
          region: DEFAULT_MANUAL_REGION,
          layout: "gameplay_facecam",
          position: "auto",
          scale: 1,
          custom: null,
        })
      }
    >
      Select region manually
    </Button>
  );

  const regionSection = hasRegion ? (
    <div>
      <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
        Source region
      </div>
      <RegionPicker
        frame={frame}
        source={source}
        region={selection.region}
        disabled={disabled}
        onChange={(region) => onChange({ region })}
      />
      {detection.regions.length > 1 ? (
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] text-zinc-500">Detected:</span>
          {detection.regions.slice(0, 4).map((region, index) => (
            <button
              key={`${region.x}-${region.y}-${index}`}
              type="button"
              onClick={() =>
                onChange({
                  region,
                  layout: "gameplay_facecam",
                  position: defaultPosition(region),
                  scale: 1,
                  custom: null,
                })
              }
              className="rounded-md border border-white/10 bg-ink-900/70 px-2 py-1 text-[10px] font-medium text-zinc-400 transition hover:border-violet-500/40 hover:text-white"
            >
              Region {index + 1}
            </button>
          ))}
        </div>
      ) : null}
      {status === "error" ? (
        <p className="mt-1 text-[10px] text-amber-300">
          Source preview unavailable — the selected region still applies to renders.
        </p>
      ) : null}
    </div>
  ) : (
    <div className="rounded-lg border border-dashed border-white/15 bg-white/[0.02] p-3">
      <p className="text-[11px] leading-relaxed text-zinc-400">
        No region selected. Drag on the source frame to choose the facecam panel, or start from a
        suggested box.
      </p>
      <div className="mt-2">{manualRegionButton}</div>
    </div>
  );

  const overlayControls =
    activeLayout === "gameplay_facecam" ? (
      <div className="space-y-3">
        <PositionPicker
          value={selection.position}
          custom={selection.custom ?? overlayNormalized}
          onChange={(position, custom) => onChange({ position, custom })}
        />
        <Slider
          label="Overlay size"
          value={selection.scale}
          min={0.4}
          max={2}
          step={0.05}
          onChange={(scale) => onChange({ scale })}
          valueLabel={`${Math.round(selection.scale * 100)}%`}
          hint="Position and size are mirrored by the renderer. You can also drag the overlay in the preview."
        />
      </div>
    ) : (
      <div className="rounded-lg border border-white/[0.07] bg-ink-900/40 p-3 text-[11px] leading-relaxed text-zinc-400">
        {activeLayout === "gameplay_only"
          ? "The facecam is cropped out of the gameplay. The output keeps the full gameplay area."
          : "The facecam region is reframed to fill the output canvas."}
      </div>
    );

  if (compact) {
    return (
      <div className="space-y-3">
        {header}
        <div className="flex gap-3">
          <div className="w-24 shrink-0 overflow-hidden rounded-lg border border-white/10 bg-black">
            <SinglePreview
              frame={frame}
              plan={activePlan}
              canvas={canvas}
              emptyLabel={hasRegion ? "Loading frame" : "No region"}
            />
          </div>
          <div className="min-w-0 flex-1 space-y-2">
            {hasRegion ? (
              <SegmentedControl
                options={[
                  { value: "off" as const, label: "Off" },
                  ...CARD_LAYOUTS.map((layout) => ({
                    value: layout,
                    label: FACECAM_LAYOUT_META[layout].short,
                  })),
                ]}
                value={selection.layout === "off" ? "off" : activeLayout}
                onChange={(value) => {
                  if (value === "off") onChange({ layout: "off" });
                  else selectLayout(value);
                }}
                className="w-full"
              />
            ) : (
              <p className="text-[10px] leading-relaxed text-zinc-500">
                Select a source region to enable facecam layouts.
              </p>
            )}
            <p className="text-[10px] leading-relaxed text-zinc-500">
              {selection.layout === "off"
                ? "Facecam layout is off — clips use the existing auto-reframe workflow."
                : FACECAM_LAYOUT_META[activeLayout].description}
            </p>
            {selection.layout !== "off" ? (
              <button
                type="button"
                onClick={() => onChange({ layout: "off" })}
                className="text-[10px] text-zinc-500 underline-offset-2 transition hover:text-violet-300 hover:underline"
              >
                Use existing auto-reframe instead
              </button>
            ) : null}
          </div>
        </div>
        {overlayControls}
        <details className="rounded-lg border border-white/[0.07] bg-ink-900/40 px-3 py-2">
          <summary className="cursor-pointer text-[11px] font-medium text-zinc-300">
            Adjust source region
          </summary>
          <div className="mt-2">{regionSection}</div>
        </details>
        {detection.notes.length ? (
          <p className="text-[10px] leading-relaxed text-zinc-500">{detection.notes[0]}</p>
        ) : null}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {header}

      <div className="grid gap-3 sm:grid-cols-3">
        {CARD_LAYOUTS.map((layout) => (
          <LayoutPreviewCard
            key={layout}
            layout={layout}
            plan={plans[layout]}
            frame={frame}
            canvas={canvas}
            selected={selection.layout === layout}
            disabled={disabled || !hasRegion}
            onSelect={() => selectLayout(layout)}
            onCustom={layout === "gameplay_facecam" ? setCustom : undefined}
          />
        ))}
      </div>

      <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div>{regionSection}</div>
        <div className="space-y-3">
          {overlayControls}
          <div className="flex flex-wrap gap-2">
            {hasRegion ? (
              <Button size="sm" variant="ghost" icon={<Crosshair className="h-3.5 w-3.5" />} onClick={resetToDetected}>
                Reset to detected
              </Button>
            ) : null}
            {selection.layout !== "off" ? (
              <Button size="sm" variant="ghost" onClick={() => onChange({ layout: "off" })}>
                Use existing reframe
              </Button>
            ) : null}
          </div>
        </div>
      </div>

      {detection.notes.length ? (
        <div className="space-y-1">
          {detection.notes.slice(0, 3).map((note) => (
            <p key={note} className="text-[10px] leading-relaxed text-zinc-500">
              {note}
            </p>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Project panel (Processing page)                                             */
/* -------------------------------------------------------------------------- */

export function FacecamProjectPanel({
  projectId,
  frameUrl,
}: {
  projectId: string;
  frameUrl?: string;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [aspectRatio, setAspectRatio] = useState<AspectRatio>("9:16");
  const query = useProjectFacecam(projectId, aspectRatio);
  const [selection, setSelection] = useState<FacecamSelection | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirtyRef = useRef(false);
  const revisionRef = useRef(0);

  const serverStamp = query.data
    ? `${query.data.fingerprint}:${query.data.selection.updated_at ?? ""}`
    : "";

  useEffect(() => {
    if (!query.data || dirtyRef.current) return;
    setSelection(query.data.selection);
  }, [serverStamp]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleChange = (patch: FacecamSelectionUpdate) => {
    revisionRef.current += 1;
    dirtyRef.current = true;
    setDirty(true);
    setSelection((current) => (current ? { ...current, ...patch } : current));
  };

  useEffect(() => {
    if (!selection || !dirty) return;
    const revision = revisionRef.current;
    const timer = window.setTimeout(async () => {
      setSaving(true);
      setError(null);
      try {
        const next = await api.updateProjectFacecam(
          projectId,
          {
            layout: selection.layout,
            region: selection.region,
            position: selection.position,
            scale: selection.scale,
            custom: selection.custom,
          },
          { aspect_ratio: aspectRatio },
        );
        queryClient.setQueryData(queryKeys.facecam(projectId, aspectRatio, "1080p"), next);
        if (revisionRef.current === revision) {
          dirtyRef.current = false;
          setDirty(false);
        }
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setSaving(false);
      }
    }, 500);
    return () => window.clearTimeout(timer);
  }, [selection, dirty, projectId, aspectRatio, queryClient]);

  const redetect = useMutation({
    mutationFn: () => api.redetectProjectFacecam(projectId, { aspect_ratio: aspectRatio }),
    onSuccess: (next) => {
      revisionRef.current += 1;
      dirtyRef.current = false;
      setDirty(false);
      setSelection(next.selection);
      queryClient.setQueryData(queryKeys.facecam(projectId, aspectRatio, "1080p"), next);
      toast.success("Facecam re-scanned", COMPOSITION_LABEL[next.detection.composition] ?? "Detection updated.");
    },
    onError: (err) => toast.error("Could not re-scan facecam", errorMessage(err)),
  });

  if (query.isLoading && !query.data) {
    return (
      <Card className="p-4">
        <div className="flex items-center gap-2 text-xs text-zinc-400">
          <Spinner /> Checking the source for a facecam…
        </div>
        <div className="mt-3 h-24 animate-pulse rounded-xl bg-white/[0.05]" />
      </Card>
    );
  }

  if (query.isError && !query.data) {
    return (
      <Alert tone="rose" title="Facecam analysis failed">
        {errorMessage(query.error)}
      </Alert>
    );
  }

  const data = query.data;
  if (!data) return null;
  const current = selection ?? data.selection;
  const detection = data.detection;
  const noFacecam = !current.region && current.layout === "off";
  const source =
    data.plans.gameplay_only?.source ?? {
      width: detection.width || 1920,
      height: detection.height || 1080,
    };

  if (noFacecam) {
    return (
      <Card className="p-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-white/10 bg-white/[0.04] text-zinc-400">
            <Camera className="h-3.5 w-3.5" />
          </div>
          <span className="font-display text-sm font-semibold text-white">Facecam layout</span>
          <Badge tone={compositionTone(detection)} dot>
            {COMPOSITION_LABEL[detection.composition] ?? detection.composition}
          </Badge>
        </div>
        <p className="mt-2 text-[11px] leading-relaxed text-zinc-400">
          No face cam was detected, so this project keeps the existing auto-reframe workflow. If this
          footage does have a facecam, select its region manually.
        </p>
        {detection.notes.length ? (
          <p className="mt-1 text-[10px] leading-relaxed text-zinc-500">{detection.notes[0]}</p>
        ) : null}
        <div className="mt-3 flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            icon={<Crosshair className="h-3.5 w-3.5" />}
            onClick={() =>
              handleChange({
                region: DEFAULT_MANUAL_REGION,
                layout: "gameplay_facecam",
                position: "auto",
                scale: 1,
                custom: null,
              })
            }
          >
            This video has a facecam
          </Button>
          <Button
            size="sm"
            variant="ghost"
            icon={<RefreshCw className={cn("h-3.5 w-3.5", redetect.isPending && "animate-spin")} />}
            loading={redetect.isPending}
            onClick={() => redetect.mutate()}
          >
            Re-scan
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <Card className="p-4 sm:p-5">
      {error ? (
        <div className="mb-3">
          <Alert tone="rose" title="Could not save the facecam selection">
            {error}
          </Alert>
        </div>
      ) : null}
      {detection.method === "none" ? (
        <div className="mb-3">
          <Alert tone="amber" title="Automatic face detection unavailable">
            Pick the facecam region manually below; the renderer will use exactly that rectangle.
          </Alert>
        </div>
      ) : null}
      <FacecamLayoutSelector
        detection={detection}
        selection={current}
        canvas={data.canvas}
        source={source}
        frameUrl={frameUrl}
        aspectRatio={aspectRatio}
        onChange={handleChange}
        onAspectChange={setAspectRatio}
        onRedetect={() => redetect.mutate()}
        redetecting={redetect.isPending}
        saving={saving}
      />
    </Card>
  );
}

/* -------------------------------------------------------------------------- */
/* Editor control (compact)                                                    */
/* -------------------------------------------------------------------------- */

export function FacecamEditorControl({
  projectId,
  frameUrl,
  settings,
  aspectRatio,
  resolution,
  onChange,
}: {
  projectId: string;
  frameUrl?: string;
  settings: RenderSettings;
  aspectRatio: AspectRatio;
  resolution: "720p" | "1080p";
  onChange: (patch: Partial<RenderSettings>) => void;
}) {
  const query = useProjectFacecam(projectId, aspectRatio, resolution);
  const data = query.data;
  const projectSelection = data?.selection;
  const detection = data?.detection;
  const canvas = data?.canvas ?? canvasForAspect(aspectRatio, resolution);

  const selection: FacecamSelection = useMemo(
    () =>
      resolveFacecamSelection({
        settings,
        project: projectSelection,
        detectionRegion: detection?.region,
      }),
    [
      settings.facecam_layout,
      settings.facecam_region,
      settings.facecam_position,
      settings.facecam_scale,
      settings.facecam_custom,
      projectSelection,
      detection?.region,
    ],
  );

  if (query.isLoading && !data) {
    return (
      <div className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-ink-900/40 p-3 text-[11px] text-zinc-400">
        <Spinner className="h-3.5 w-3.5" /> Checking for a facecam…
      </div>
    );
  }

  if (!detection) {
    return (
      <Alert tone="amber" title="Facecam analysis unavailable">
        The project source could not be analyzed. Open the processing page to select a region manually.
      </Alert>
    );
  }

  const source =
    data?.plans.gameplay_only?.source ?? {
      width: detection.width || 1920,
      height: detection.height || 1080,
    };

  const handleChange = (patch: FacecamSelectionUpdate) => {
    const next: Partial<RenderSettings> = {};
    if (patch.layout !== undefined) next.facecam_layout = patch.layout;
    if (patch.region !== undefined) next.facecam_region = patch.region;
    if (patch.position !== undefined) next.facecam_position = patch.position;
    if (patch.scale !== undefined) next.facecam_scale = patch.scale;
    if (patch.custom !== undefined) next.facecam_custom = patch.custom;
    onChange(next);
  };

  return (
    <div className="rounded-xl border border-white/[0.07] bg-ink-900/40 p-3">
      <FacecamLayoutSelector
        compact
        detection={detection}
        selection={selection}
        canvas={canvas}
        source={source}
        frameUrl={frameUrl}
        onChange={handleChange}
      />
    </div>
  );
}
