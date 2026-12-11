import type {
  AutoProcessConfig,
  AutoProcessRun,
  CaptionAnimationStyle,
  CaptionBackground,
  SocialPlatform,
} from "./types";

/**
 * Shared defaults and labels for the auto process & publish panel.
 *
 * The panel is opt-in: ``DEFAULT_AUTO_PROCESS_CONFIG`` is safe by design
 * (captions on, save-only, approval required, public uploads unconfirmed).
 */

export interface CaptionAnimationOption {
  value: CaptionAnimationStyle;
  label: string;
  description: string;
}

export const CAPTION_ANIMATION_OPTIONS: CaptionAnimationOption[] = [
  {
    value: "word_highlight",
    label: "Word highlight",
    description: "Each word pops in with the accent colour.",
  },
  {
    value: "karaoke",
    label: "Karaoke",
    description: "The full line fades in and sweeps with the speaker.",
  },
  {
    value: "pop_up",
    label: "Pop-up",
    description: "Short word groups scale in, one beat at a time.",
  },
  {
    value: "static",
    label: "Static",
    description: "No motion. Every line appears fully formed.",
  },
  {
    value: "dynamic_emphasis",
    label: "Dynamic emphasis",
    description: "Bouncy words with extra lift on the key phrase.",
  },
];

export const CAPTION_ANIMATION_LABELS: Record<CaptionAnimationStyle, string> = Object.fromEntries(
  CAPTION_ANIMATION_OPTIONS.map((option) => [option.value, option.label]),
) as Record<CaptionAnimationStyle, string>;

export const CAPTION_BACKGROUND_OPTIONS: Array<{
  value: CaptionBackground;
  label: string;
  description: string;
}> = [
  { value: "none", label: "None", description: "Text and outline only." },
  { value: "solid", label: "Solid box", description: "Opaque bar behind every line." },
  { value: "semi", label: "Semi-transparent", description: "Soft tinted box that keeps the video visible." },
];

export const CAPTION_BACKGROUND_LABELS: Record<CaptionBackground, string> = {
  none: "None",
  solid: "Solid box",
  semi: "Semi-transparent",
};

export const CAPTION_POSITION_OPTIONS: Array<{
  value: AutoProcessConfig["caption"]["position"];
  label: string;
}> = [
  { value: "top", label: "Top" },
  { value: "lower_middle", label: "Lower middle (safe area)" },
  { value: "middle", label: "Center" },
  { value: "bottom", label: "Bottom" },
];

export const EDITING_PRESETS: Array<{
  value: Exclude<AutoProcessConfig["editing_preset"], undefined>;
  label: string;
  description: string;
}> = [
  { value: "viral_shorts", label: "Viral Shorts", description: "Bold captions, quick pacing and subtle zooms." },
  { value: "gaming", label: "Gaming", description: "Gameplay-first framing with a facecam overlay." },
  { value: "podcast", label: "Podcast", description: "Clean subtitles and speaker-focused framing." },
  { value: "minimal", label: "Minimal", description: "Professional captions with no extra effects." },
  { value: "custom", label: "Custom", description: "Use the settings below exactly as configured." },
];

export const YOUTUBE_CATEGORIES: Array<{ id: string; label: string }> = [
  { id: "1", label: "Film & Animation" },
  { id: "2", label: "Autos & Vehicles" },
  { id: "10", label: "Music" },
  { id: "15", label: "Pets & Animals" },
  { id: "17", label: "Sports" },
  { id: "19", label: "Travel & Events" },
  { id: "20", label: "Gaming" },
  { id: "22", label: "People & Blogs" },
  { id: "23", label: "Comedy" },
  { id: "24", label: "Entertainment" },
  { id: "25", label: "News & Politics" },
  { id: "26", label: "Howto & Style" },
  { id: "27", label: "Education" },
  { id: "28", label: "Science & Technology" },
  { id: "29", label: "Nonprofits & Activism" },
];

export const AUTO_PROCESS_STEPS = [
  { key: "source", label: "Source" },
  { key: "clips", label: "Clips" },
  { key: "analysis", label: "Analysis" },
  { key: "captions", label: "Captions" },
  { key: "render", label: "Render" },
  { key: "metadata", label: "Metadata" },
  { key: "validation", label: "Validate" },
  { key: "approval", label: "Approval" },
  { key: "publish", label: "Publish" },
] as const;

export const PLATFORM_LABELS: Record<SocialPlatform, string> = {
  youtube: "YouTube Shorts",
  instagram: "Instagram Reels",
};

type ConfiguredPreset = NonNullable<AutoProcessConfig["editing_preset"]>;

// Keep these overrides in sync with backend/app/services/auto_process.py.
// They are intentionally small: presets never replace user-edited values.
const PRESET_OVERRIDES: Record<
  Exclude<ConfiguredPreset, "custom">,
  {
    caption?: Partial<AutoProcessConfig["caption"]>;
    render?: Partial<AutoProcessConfig["render"]>;
    youtube?: Partial<AutoProcessConfig["youtube"]>;
  }
> = {
  viral_shorts: {
    caption: { preset: "bold_viral", animation: "dynamic_emphasis", position: "lower_middle", uppercase: true },
    render: { remove_dead_air: true, zoom: true, zoom_amount: 0.05, facecam_enabled: true },
    youtube: { destination: "shorts", auto_metadata: true },
  },
  gaming: {
    caption: { preset: "bold_viral", animation: "word_highlight", position: "lower_middle" },
    render: {
      facecam_enabled: true,
      facecam_layout: "gameplay_facecam",
      facecam_position: "auto",
      zoom: true,
      zoom_amount: 0.03,
    },
    youtube: { destination: "shorts", auto_metadata: true, category_id: "20" },
  },
  podcast: {
    caption: { preset: "modern_podcast", animation: "karaoke", position: "lower_middle", uppercase: false },
    render: {
      facecam_enabled: true,
      facecam_layout: "gameplay_facecam",
      remove_dead_air: true,
      zoom: false,
    },
    youtube: { destination: "regular", auto_metadata: true, category_id: "22" },
  },
  minimal: {
    caption: { preset: "minimal", animation: "static", position: "lower_middle", uppercase: false },
    render: { facecam_enabled: false, remove_dead_air: false, zoom: false },
    youtube: { destination: "regular", auto_metadata: true },
  },
};

export function applyEditingPreset(
  config: AutoProcessConfig,
  preset: ConfiguredPreset | undefined,
): AutoProcessConfig {
  if (!preset || preset === "custom") return { ...config, editing_preset: "custom" };
  const overrides = PRESET_OVERRIDES[preset];
  return {
    ...config,
    caption: { ...config.caption, ...overrides.caption },
    render: { ...config.render, ...overrides.render },
    youtube: { ...config.youtube, ...overrides.youtube },
    editing_preset: preset,
  };
}

export function defaultAutoProcessConfig(): AutoProcessConfig {
  return {
    caption: {
      enabled: true,
      preset: "modern_podcast",
      animation: "word_highlight",
      font: "Arial",
      size: 62,
      text_color: "#FFFFFF",
      highlight_color: "#8B5CF6",
      position: "bottom",
      background: "none",
      background_color: "#000000",
      outline: true,
      outline_color: "#000000",
      outline_width: 4,
      shadow: true,
      uppercase: false,
    },
    render: {
      resolution: "1080p",
      // ``null`` keeps whatever aspect ratio the clip already uses.
      aspect_ratio: null,
      video_format: "mp4",
      quality: 18,
      music_track: null,
      music_volume: 0.12,
      burn_captions: true,
      remove_dead_air: false,
      dead_air_threshold_sec: 0.85,
      facecam_enabled: true,
      facecam_layout: "auto",
      facecam_position: "auto",
      zoom: false,
      zoom_amount: 0.04,
      normalize_audio: true,
    },
    youtube: {
      enabled: true,
      account_id: null,
      title: "",
      description: "",
      tags: [],
      keywords: [],
      visibility: "private",
      made_for_kids: false,
      category_id: "22",
      use_custom_thumbnail: true,
      destination: "shorts",
      auto_metadata: true,
    },
    instagram: {
      enabled: true,
      account_id: null,
      caption: "",
      hashtags: [],
      mentions: [],
      share_to_feed: true,
    },
    publishing: {
      mode: "save_only",
      require_approval: true,
      confirm_public: false,
    },
    clip_ids: [],
    max_clips: 5,
    editing_preset: "custom",
  };
}

/** Comma / newline separated text -> trimmed unique list. */
export function splitList(value: string): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const part of value.split(/[,\n;]+/)) {
    const text = part.trim();
    if (!text) continue;
    const key = text.toLocaleLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(text);
  }
  return result;
}

export function joinList(values: string[] | null | undefined): string {
  return (values ?? []).join(", ");
}

/** True when the run has finished and needs no more polling. */
export function isRunFinished(run: AutoProcessRun | undefined): boolean {
  if (!run) return false;
  return run.status === "COMPLETED" || run.status === "FAILED" || run.status === "CANCELLED";
}

/** Short human summary of what the run will do, used on the review panel. */
export function describePublishing(config: AutoProcessConfig): string {
  const platforms = [
    config.youtube.enabled ? "YouTube Shorts" : null,
    config.instagram.enabled ? "Instagram Reels" : null,
  ].filter(Boolean);
  if (config.publishing.mode === "save_only") return "Render and save locally";
  if (!platforms.length) return "Publishing is on but no platform is enabled";
  const target = platforms.join(" + ");
  return config.publishing.require_approval
    ? `Render, then wait for approval before ${target}`
    : `Render and publish to ${target}`;
}
