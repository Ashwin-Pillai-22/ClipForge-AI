import type {
  AspectRatio,
  FacecamCrop,
  FacecamLayout,
  FacecamPlan,
  FacecamPosition,
  FacecamRegion,
  FacecamSelection,
  RenderSettings,
} from "./types";

// Mirrors backend `facecam_layout.py` so the live preview moves immediately.
// The renderer remains the source of truth; this only draws the preview.
const OVERLAY_BASE_FRACTION = { portrait: 0.34, square: 0.30, landscape: 0.26 } as const;
const OVERLAY_MARGIN_FRACTION = 0.035;
const MIN_REGION = 0.04;

const CANVAS_DIMS: Record<AspectRatio, [number, number]> = {
  "9:16": [1080, 1920],
  "16:9": [1920, 1080],
  "1:1": [1080, 1080],
};

function clamp(value: number, low: number, high: number) {
  return Math.max(low, Math.min(high, value));
}

function even(value: number) {
  return Math.max(2, Math.round(value / 2) * 2);
}

function normalizedRect(rect: FacecamRegion, width: number, height: number): FacecamRegion {
  return {
    x: Number((rect.x / Math.max(1, width)).toFixed(6)),
    y: Number((rect.y / Math.max(1, height)).toFixed(6)),
    w: Number((rect.w / Math.max(1, width)).toFixed(6)),
    h: Number((rect.h / Math.max(1, height)).toFixed(6)),
  };
}

export function canvasForAspect(aspect: AspectRatio, resolution: "720p" | "1080p" = "1080p") {
  const [width, height] = CANVAS_DIMS[aspect] ?? CANVAS_DIMS["9:16"];
  const scale = resolution === "720p" ? 2 / 3 : 1;
  return { width: even(width * scale), height: even(height * scale) };
}

export function computeOverlayRect({
  canvasWidth,
  canvasHeight,
  facecamAspect,
  position,
  scale,
  custom,
}: {
  canvasWidth: number;
  canvasHeight: number;
  facecamAspect: number;
  position: FacecamPosition;
  scale: number;
  custom: { x: number; y: number } | null;
}): FacecamCrop {
  const canvasAspect = canvasWidth / Math.max(1, canvasHeight);
  const key = canvasAspect < 0.8 ? "portrait" : canvasAspect < 1.25 ? "square" : "landscape";
  const safeScale = clamp(Number(scale) || 1, 0.4, 2.0);

  let targetW = canvasWidth * OVERLAY_BASE_FRACTION[key] * safeScale;
  targetW = Math.max(canvasWidth * 0.12, Math.min(canvasWidth * 0.62, targetW));
  let targetH = targetW / Math.max(0.2, facecamAspect);
  const maxH = canvasHeight * 0.62;
  if (targetH > maxH) {
    targetH = maxH;
    targetW = targetH * facecamAspect;
  }

  const width = Math.min(canvasWidth - 4, even(targetW));
  const height = Math.min(canvasHeight - 4, even(targetH));
  const margin = Math.max(4, even(canvasWidth * OVERLAY_MARGIN_FRACTION));

  let x: number;
  let y: number;
  if (position === "custom" && custom) {
    x = Math.round(clamp(custom.x, 0, 1) * canvasWidth);
    y = Math.round(clamp(custom.y, 0, 1) * canvasHeight);
  } else if (position === "top-left") {
    x = margin;
    y = margin;
  } else if (position === "bottom-left") {
    x = margin;
    y = canvasHeight - height - margin;
  } else if (position === "bottom-right") {
    x = canvasWidth - width - margin;
    y = canvasHeight - height - margin;
  } else {
    x = canvasWidth - width - margin;
    y = margin;
  }
  return {
    x: clamp(x, 0, canvasWidth - width),
    y: clamp(y, 0, canvasHeight - height),
    w: width,
    h: height,
  };
}

export function regionToRect(region: FacecamRegion, width: number, height: number): FacecamCrop {
  const w = clamp(region.w, MIN_REGION, 1);
  const h = clamp(region.h, MIN_REGION, 1);
  const x = clamp(region.x, 0, 1 - w);
  const y = clamp(region.y, 0, 1 - h);
  const rectW = Math.min(width, even(w * width));
  const rectH = Math.min(height, even(h * height));
  const rectX = Math.max(0, Math.min(width - rectW, even(x * width)));
  const rectY = Math.max(0, Math.min(height - rectH, even(y * height)));
  return { x: rectX, y: rectY, w: rectW, h: rectH };
}

export function fitToAspect(rect: FacecamCrop, aspect: number): FacecamCrop {
  if (rect.w <= 0 || rect.h <= 0 || aspect <= 0) return rect;
  const current = rect.w / rect.h;
  if (current > aspect) {
    const newW = Math.min(rect.w, even(rect.h * aspect));
    return { x: rect.x + Math.floor((rect.w - newW) / 2), y: rect.y, w: newW, h: rect.h };
  }
  const newH = Math.min(rect.h, even(rect.w / aspect));
  return { x: rect.x, y: rect.y + Math.floor((rect.h - newH) / 2), w: rect.w, h: newH };
}

export function gameplayRect(facecam: FacecamCrop, width: number, height: number): FacecamCrop {
  const minShare = 0.15;
  const candidates: FacecamCrop[] = [];
  if (facecam.x >= width * minShare) candidates.push({ x: 0, y: 0, w: facecam.x, h: height });
  if (facecam.x + facecam.w <= width * (1 - minShare)) {
    const rightX = facecam.x + facecam.w;
    candidates.push({ x: rightX, y: 0, w: width - rightX, h: height });
  }
  if (facecam.y >= height * minShare) candidates.push({ x: 0, y: 0, w: width, h: facecam.y });
  if (facecam.y + facecam.h <= height * (1 - minShare)) {
    const belowY = facecam.y + facecam.h;
    candidates.push({ x: 0, y: belowY, w: width, h: height - belowY });
  }
  if (!candidates.length) return { x: 0, y: 0, w: width, h: height };
  return candidates.reduce((best, candidate) =>
    candidate.w * candidate.h > best.w * best.h ? candidate : best,
  );
}

export type FacecamCardLayout = "gameplay_facecam" | "gameplay_only" | "facecam_only";

export function computePlans({
  sourceWidth,
  sourceHeight,
  region,
  canvasWidth,
  canvasHeight,
  position,
  scale,
  custom,
}: {
  sourceWidth: number;
  sourceHeight: number;
  region: FacecamRegion | null | undefined;
  canvasWidth: number;
  canvasHeight: number;
  position: FacecamPosition;
  scale: number;
  custom: { x: number; y: number } | null;
}): Record<FacecamCardLayout, FacecamPlan> {
  const source = { width: Math.max(2, Math.round(sourceWidth)), height: Math.max(2, Math.round(sourceHeight)) };
  const canvas = { width: Math.max(2, Math.round(canvasWidth)), height: Math.max(2, Math.round(canvasHeight)) };
  const canvasAspect = canvas.width / canvas.height;
  const sourceAspect = source.width / source.height;

  const facecamRect = region ? regionToRect(region, source.width, source.height) : null;
  const gameplay = facecamRect
    ? gameplayRect(facecamRect, source.width, source.height)
    : { x: 0, y: 0, w: source.width, h: source.height };
  const gameplayFit = fitToAspect(gameplay, canvasAspect);

  const base = (
    layout: FacecamCardLayout,
    baseCrop: FacecamCrop,
    facecamCrop: FacecamCrop | null,
    overlay: FacecamCrop | null,
    notes: string[],
  ): FacecamPlan => ({
    layout,
    available: true,
    source,
    canvas,
    canvas_aspect: canvasAspect,
    source_aspect: sourceAspect,
    base_crop: { ...baseCrop, normalized: normalizedRect(baseCrop, source.width, source.height) },
    facecam_crop: facecamCrop
      ? { ...facecamCrop, normalized: normalizedRect(facecamCrop, source.width, source.height) }
      : null,
    overlay: overlay
      ? { ...overlay, normalized: normalizedRect(overlay, canvas.width, canvas.height) }
      : null,
    notes,
  });

  const plans: Record<FacecamCardLayout, FacecamPlan> = {
    gameplay_only: base("gameplay_only", gameplayFit, null, null, [
      "Facecam excluded from the gameplay crop.",
    ]),
    facecam_only: {
      layout: "facecam_only",
      available: false,
      notes: ["Select a facecam region to use this layout."],
    },
    gameplay_facecam: {
      layout: "gameplay_facecam",
      available: false,
      notes: ["Select a facecam region to use this layout."],
    },
  };

  if (facecamRect) {
    const facecamFit = fitToAspect(facecamRect, canvasAspect);
    const facecamAspect = facecamRect.w / Math.max(1, facecamRect.h);
    const overlay = computeOverlayRect({
      canvasWidth: canvas.width,
      canvasHeight: canvas.height,
      facecamAspect,
      position,
      scale,
      custom,
    });
    plans.facecam_only = base("facecam_only", facecamFit, null, null, [
      "Facecam region reframed to fill the canvas.",
    ]);
    plans.gameplay_facecam = base(
      "gameplay_facecam",
      gameplayFit,
      facecamRect,
      overlay,
      [`Facecam overlaid at ${position}.`],
    );
  }

  return plans;
}

export function defaultPosition(region: FacecamRegion | null | undefined): FacecamPosition {
  if (!region) return "top-right";
  const cx = region.x + region.w / 2;
  const cy = region.y + region.h / 2;
  return `${cy >= 0.5 ? "bottom" : "top"}-${cx >= 0.5 ? "right" : "left"}` as FacecamPosition;
}

/**
 * Merge clip-level overrides with the project's detected/saved selection.
 *
 * The editor and the compact layout control must resolve "auto" the same way,
 * otherwise the cards show one layout while the player composites another.
 */
export function resolveFacecamSelection({
  settings,
  project,
  detectionRegion,
}: {
  settings: Pick<
    RenderSettings,
    | "facecam_layout"
    | "facecam_region"
    | "facecam_position"
    | "facecam_scale"
    | "facecam_custom"
  >;
  project?: FacecamSelection | null;
  detectionRegion?: FacecamRegion | null;
}): FacecamSelection {
  return {
    layout: settings.facecam_layout === "auto" ? (project?.layout ?? "auto") : settings.facecam_layout,
    region: settings.facecam_region ?? project?.region ?? detectionRegion ?? null,
    position: settings.facecam_position === "auto" ? (project?.position ?? "auto") : settings.facecam_position,
    scale: settings.facecam_scale ?? project?.scale ?? 1,
    custom: settings.facecam_custom ?? project?.custom ?? null,
  };
}

/** Map the saved layout value to the three preview/export compositions. */
export function resolveFacecamCardLayout(
  layout: FacecamLayout,
  region: FacecamRegion | null | undefined,
): FacecamCardLayout | null {
  if (!region || layout === "off") return null;
  if (layout === "gameplay_facecam" || layout === "gameplay_only" || layout === "facecam_only") {
    return layout;
  }
  return "gameplay_facecam";
}

export function overlayForPlan(
  plan: FacecamPlan | null | undefined,
  canvas: { width: number; height: number },
  selection: Pick<FacecamSelection, "position" | "scale" | "custom">,
): FacecamCrop | null {
  if (!plan?.facecam_crop) return plan?.overlay ?? null;
  const region = plan.facecam_crop.normalized ?? plan.facecam_crop;
  return computeOverlayRect({
    canvasWidth: canvas.width,
    canvasHeight: canvas.height,
    facecamAspect: plan.facecam_crop.w / Math.max(1, plan.facecam_crop.h),
    position: selection.position === "auto" ? defaultPosition(region) : selection.position,
    scale: selection.scale,
    custom: selection.custom,
  });
}

export function regionFromDrag(
  start: { x: number; y: number },
  end: { x: number; y: number },
): FacecamRegion {
  const x = Math.min(start.x, end.x);
  const y = Math.min(start.y, end.y);
  const w = Math.abs(end.x - start.x);
  const h = Math.abs(end.y - start.y);
  return {
    x: clamp(x, 0, 1 - 0.02),
    y: clamp(y, 0, 1 - 0.02),
    w: clamp(w, 0.02, 1),
    h: clamp(h, 0.02, 1),
  };
}

export function clampRegion(region: FacecamRegion): FacecamRegion {
  const w = clamp(region.w, 0.02, 1);
  const h = clamp(region.h, 0.02, 1);
  return {
    x: clamp(region.x, 0, 1 - w),
    y: clamp(region.y, 0, 1 - h),
    w,
    h,
  };
}

export const FACECAM_LAYOUT_META = {
  gameplay_facecam: {
    label: "Gameplay + Facecam",
    short: "Both",
    description: "Crop out the embedded cam, then overlay it on the reframed gameplay.",
  },
  gameplay_only: {
    label: "Gameplay Only",
    short: "Gameplay",
    description: "Keep the gameplay and remove the facecam entirely.",
  },
  facecam_only: {
    label: "Facecam Only",
    short: "Facecam",
    description: "Reframe the facecam region to fill the output canvas.",
  },
} as const;

export const DEFAULT_MANUAL_REGION: FacecamRegion = { x: 0.68, y: 0.04, w: 0.28, h: 0.3 };
