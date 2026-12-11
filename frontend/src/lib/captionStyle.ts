import type { AspectRatio, CaptionAnimation, CaptionPosition, ClipMood, MoodId, RenderSettings } from "./types";

export interface CaptionStylePreview {
  font: string;
  size: number;
  bold: number;
  uppercase: boolean;
  spacing: string;
  outlineWidth: number;
  position: CaptionPosition;
  marginV: number;
  animation: CaptionAnimation;
  maxWords: number;
  pill: boolean;
  textColor: string;
  highlightColor: string;
  outlineColor: string;
}

// Mirrors backend MOOD_PRESETS so the live preview matches the burned render.
export const MOOD_PREVIEW: Record<MoodId, CaptionStylePreview> = {
  exciting: {
    font: "'Arial Black', Impact, sans-serif",
    size: 74,
    bold: 900,
    uppercase: true,
    spacing: "-0.01em",
    outlineWidth: 6.5,
    position: "middle",
    marginV: 900,
    animation: "scale",
    maxWords: 3,
    pill: false,
    textColor: "#FFFFFF",
    highlightColor: "#FFD400",
    outlineColor: "#000000",
  },
  funny: {
    font: "'Arial Black', Impact, sans-serif",
    size: 70,
    bold: 900,
    uppercase: false,
    spacing: "-0.01em",
    outlineWidth: 6,
    position: "bottom",
    marginV: 300,
    animation: "bounce",
    maxWords: 4,
    pill: false,
    textColor: "#FFFFFF",
    highlightColor: "#22D3EE",
    outlineColor: "#111111",
  },
  dramatic: {
    font: "Georgia, 'Times New Roman', serif",
    size: 58,
    bold: 500,
    uppercase: false,
    spacing: "0.04em",
    outlineWidth: 2.8,
    position: "bottom",
    marginV: 270,
    animation: "fade",
    maxWords: 5,
    pill: false,
    textColor: "#F4EBDD",
    highlightColor: "#E8B04B",
    outlineColor: "#1A1208",
  },
  inspirational: {
    font: "Verdana, Inter, sans-serif",
    size: 60,
    bold: 700,
    uppercase: false,
    spacing: "0.01em",
    outlineWidth: 4,
    position: "bottom",
    marginV: 300,
    animation: "slide",
    maxWords: 5,
    pill: false,
    textColor: "#FFFFFF",
    highlightColor: "#34D399",
    outlineColor: "#052E1B",
  },
  educational: {
    font: "'Segoe UI', Inter, sans-serif",
    size: 56,
    bold: 700,
    uppercase: false,
    spacing: "0em",
    outlineWidth: 3,
    position: "bottom",
    marginV: 260,
    animation: "fade",
    maxWords: 6,
    pill: false,
    textColor: "#F5F5F5",
    highlightColor: "#38BDF8",
    outlineColor: "#0B1220",
  },
  angry: {
    font: "Impact, 'Arial Black', sans-serif",
    size: 78,
    bold: 900,
    uppercase: true,
    spacing: "0em",
    outlineWidth: 7,
    position: "middle",
    marginV: 920,
    animation: "shake",
    maxWords: 3,
    pill: false,
    textColor: "#FFFFFF",
    highlightColor: "#EF4444",
    outlineColor: "#000000",
  },
  sad: {
    font: "Georgia, 'Times New Roman', serif",
    size: 54,
    bold: 500,
    uppercase: false,
    spacing: "0.03em",
    outlineWidth: 2,
    position: "bottom",
    marginV: 280,
    animation: "fade",
    maxWords: 5,
    pill: false,
    textColor: "#E5E7EB",
    highlightColor: "#A78BFA",
    outlineColor: "#111827",
  },
  conversational: {
    font: "Inter Variable, Inter, sans-serif",
    size: 62,
    bold: 800,
    uppercase: false,
    spacing: "-0.02em",
    outlineWidth: 4,
    position: "bottom",
    marginV: 300,
    animation: "pop",
    maxWords: 5,
    pill: true,
    textColor: "#FFFFFF",
    highlightColor: "#8B5CF6",
    outlineColor: "#000000",
  },
};

// Mirrors backend DEFAULT_PALETTES. Used when a manual mood override has no
// persisted palette attached to it.
export const MOOD_PALETTE_PREVIEW: Record<MoodId, { text: string; accent: string; outline: string; emphasis: string }> = {
  exciting: { text: "#FFFFFF", accent: "#FFD400", outline: "#000000", emphasis: "#FF7A00" },
  funny: { text: "#FFFFFF", accent: "#22D3EE", outline: "#111111", emphasis: "#FDE047" },
  dramatic: { text: "#F4EBDD", accent: "#E8B04B", outline: "#1A1208", emphasis: "#F59E0B" },
  inspirational: { text: "#FFFFFF", accent: "#34D399", outline: "#052E1B", emphasis: "#A7F3D0" },
  educational: { text: "#F5F5F5", accent: "#38BDF8", outline: "#0B1220", emphasis: "#BAE6FD" },
  angry: { text: "#FFFFFF", accent: "#EF4444", outline: "#000000", emphasis: "#FCA5A5" },
  sad: { text: "#E5E7EB", accent: "#A78BFA", outline: "#111827", emphasis: "#C4B5FD" },
  conversational: { text: "#FFFFFF", accent: "#8B5CF6", outline: "#000000", emphasis: "#C4B5FD" },
};

// Mirrors backend PRESETS. CSS font stacks are preview-only; the burned render
// uses the first family of the stack.
export const PRESET_PREVIEW: Record<string, CaptionStylePreview> = {
  modern_podcast: {
    font: "Inter Variable, Inter, sans-serif",
    size: 64,
    bold: 800,
    uppercase: false,
    spacing: "-0.02em",
    outlineWidth: 4,
    position: "bottom",
    marginV: 300,
    animation: "pop",
    maxWords: 5,
    pill: true,
    textColor: "#FFFFFF",
    highlightColor: "#8B5CF6",
    outlineColor: "#000000",
  },
  minimal: {
    font: "Inter Variable, Inter, sans-serif",
    size: 52,
    bold: 600,
    uppercase: false,
    spacing: "-0.01em",
    outlineWidth: 2,
    position: "bottom",
    marginV: 230,
    animation: "none",
    maxWords: 6,
    pill: false,
    textColor: "#F5F5F5",
    highlightColor: "#D4D4D8",
    outlineColor: "#111111",
  },
  bold_viral: {
    font: "'Arial Black', Impact, sans-serif",
    size: 76,
    bold: 900,
    uppercase: true,
    spacing: "-0.01em",
    outlineWidth: 7,
    position: "middle",
    marginV: 960,
    animation: "pop",
    maxWords: 3,
    pill: true,
    textColor: "#FFFFFF",
    highlightColor: "#FFD400",
    outlineColor: "#000000",
  },
  cinematic: {
    font: "Georgia, 'Times New Roman', serif",
    size: 56,
    bold: 500,
    uppercase: false,
    spacing: "0.04em",
    outlineWidth: 2.5,
    position: "bottom",
    marginV: 260,
    animation: "fade",
    maxWords: 5,
    pill: false,
    textColor: "#F4EBDD",
    highlightColor: "#E8B04B",
    outlineColor: "#1A1208",
  },
};

export const ASPECT_DIMS: Record<AspectRatio, { width: number; height: number }> = {
  "9:16": { width: 1080, height: 1920 },
  "16:9": { width: 1920, height: 1080 },
  "1:1": { width: 1080, height: 1080 },
};

export interface ResolvedCaptionStyle extends CaptionStylePreview {
  preset: string;
  moodId: MoodId | undefined;
  useMoodStyle: boolean;
  custom: boolean;
  emphasisColor: string;
  sentenceMode: boolean;
  emphasisOn: boolean;
  captionsEnabled: boolean;
}

/**
 * Single source of truth for the effective caption style. The editor controls,
 * the live preview and the backend subtitle builder must all resolve to these
 * values, otherwise a preset/mood silently overrides what the UI shows.
 */
export function resolveCaptionStyle(
  settings: Partial<RenderSettings>,
  mood?: Partial<ClipMood> | null,
): ResolvedCaptionStyle {
  const moodId = mood?.mood as MoodId | undefined;
  const moodEnabled = Boolean(moodId) && settings.mood_mode !== "off" && settings.mood_styling !== false;
  const custom = settings.custom_caption_style === true;
  const useMoodStyle = moodEnabled && !custom && Boolean(moodId);

  const preset = useMoodStyle
    ? (mood?.recommended_style ?? "modern_podcast")
    : (settings.caption_preset ?? "modern_podcast");
  const presetPreview = PRESET_PREVIEW[preset] ?? PRESET_PREVIEW.modern_podcast;
  const moodPreview = useMoodStyle && moodId ? MOOD_PREVIEW[moodId] : undefined;
  const palette = useMoodStyle && moodId ? (mood?.palette ?? MOOD_PALETTE_PREVIEW[moodId]) : undefined;

  // Manual overrides only win when the user opted in; otherwise the preset or
  // mood package owns typography. This mirrors subtitle_generator.style_from_settings.
  const size = useMoodStyle && moodPreview ? moodPreview.size : custom ? (settings.caption_size ?? presetPreview.size) : presetPreview.size;
  const position =
    useMoodStyle && moodPreview ? moodPreview.position : custom ? (settings.caption_position ?? presetPreview.position) : presetPreview.position;
  const marginV =
    useMoodStyle && moodPreview ? moodPreview.marginV : custom ? (settings.caption_margin_v ?? presetPreview.marginV) : presetPreview.marginV;
  const outlineWidth =
    useMoodStyle && moodPreview
      ? moodPreview.outlineWidth
      : custom
        ? (settings.outline_width ?? presetPreview.outlineWidth)
        : presetPreview.outlineWidth;
  const uppercase =
    useMoodStyle && moodPreview ? moodPreview.uppercase : custom ? Boolean(settings.uppercase) : presetPreview.uppercase;
  const font = useMoodStyle && moodPreview ? moodPreview.font : custom && settings.caption_font ? settings.caption_font : presetPreview.font;
  const bold = useMoodStyle && moodPreview ? moodPreview.bold : presetPreview.bold;
  const spacing = useMoodStyle && moodPreview ? moodPreview.spacing : presetPreview.spacing;
  const maxWords = useMoodStyle && moodPreview ? moodPreview.maxWords : presetPreview.maxWords;
  const pill = useMoodStyle && moodPreview ? moodPreview.pill : presetPreview.pill;

  const textColor = palette?.text ?? (custom ? settings.text_color : presetPreview.textColor) ?? "#FFFFFF";
  const highlightColor = palette?.accent ?? (custom ? settings.highlight_color : presetPreview.highlightColor) ?? "#8B5CF6";
  const emphasisColor = palette?.emphasis ?? highlightColor;
  const outlineColor = palette?.outline ?? (custom ? settings.outline_color : presetPreview.outlineColor) ?? "#000000";

  // Explicit animation wins, then the mood package (even with a manual
  // typography override), then the preset default.
  const moodAnimation: CaptionAnimation | undefined =
    moodId && settings.mood_mode !== "off" && settings.mood_styling !== false
      ? (mood?.animation ?? MOOD_PREVIEW[moodId].animation)
      : undefined;
  const animation: CaptionAnimation =
    settings.caption_animation && settings.caption_animation !== "auto"
      ? settings.caption_animation
      : (moodAnimation ?? presetPreview.animation);

  return {
    font,
    size,
    bold,
    uppercase,
    spacing,
    outlineWidth,
    position,
    marginV,
    animation,
    maxWords,
    pill,
    textColor,
    highlightColor,
    outlineColor,
    emphasisColor,
    preset,
    moodId,
    useMoodStyle,
    custom,
    sentenceMode: settings.caption_mode === "sentence",
    emphasisOn: settings.emphasis_highlight !== false,
    captionsEnabled: settings.captions_enabled !== false,
  };
}

/** First family of a CSS font stack, suitable for the ASS Fontname field. */
export function primaryFontName(stack: string): string {
  return stack.split(",")[0].replace(/['"]/g, "").trim();
}

/**
 * Font/stroke size as a percentage of the output frame width. 1cqw === 1% of
 * the preview canvas width, so a caption styled at N% of the frame renders at
 * exactly the same relative size in the preview and the exported MP4.
 */
export function captionScale(style: Pick<CaptionStylePreview, "size" | "outlineWidth">, aspect: AspectRatio) {
  const dims = ASPECT_DIMS[aspect] ?? ASPECT_DIMS["9:16"];
  const heightScale = Math.max(0.7, Math.min(1.8, dims.height / 1920));
  // Mirror subtitle_generator.build_ass exactly: integer font size with an 18px
  // floor, and a two-decimal outline width.
  const fontPx = Math.max(18, Math.round(style.size * heightScale));
  const outlinePx = Math.round(style.outlineWidth * heightScale * 100) / 100;
  return {
    dims,
    heightScale,
    fontCqw: (fontPx / dims.width) * 100,
    outlineCqw: (outlinePx / dims.width) * 100,
  };
}
