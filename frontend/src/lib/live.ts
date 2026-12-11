import type { Tone } from "./status";
import type {
  ClipPotential,
  LiveConfig,
  LivePlatform,
  LiveSession,
  LiveStats,
  SensitivityLevel,
} from "./types";

export const LIVE_PLATFORM_LABELS: Record<LivePlatform, string> = {
  youtube: "YouTube Live",
  twitch: "Twitch",
  hls: "HLS stream",
};

export const LIVE_PLATFORM_SHORT: Record<LivePlatform, string> = {
  youtube: "YouTube",
  twitch: "Twitch",
  hls: "HLS",
};

/** Client-side hint only. The backend re-detects the platform from the URL. */
export function detectLivePlatform(url: string): LivePlatform | null {
  const value = url.trim().toLowerCase();
  if (!value) return null;
  if (/(?:youtube\.com|youtu\.be)/.test(value)) return "youtube";
  if (/twitch\.tv/.test(value)) return "twitch";
  if (/\.m3u8(?:$|[?#])/.test(value)) return "hls";
  return null;
}

export const DEFAULT_LIVE_CONFIG: LiveConfig = {
  auto_clip: true,
  pre_event_sec: 40,
  post_event_sec: 10,
  min_viral_score: 65,
  sensitivity: 0.5,
  sensitivity_level: "balanced",
  segment_sec: 3,
  buffer_seconds: 120,
  cooldown_sec: 25,
  merge_sec: 8,
};

export function resolveLiveConfig(session: LiveSession | null | undefined): LiveConfig {
  return { ...DEFAULT_LIVE_CONFIG, ...(session?.config_json ?? {}) };
}

/** Shared labels/options for the recorded and live detection controls. */
export const SENSITIVITY_LEVELS: SensitivityLevel[] = ["low", "balanced", "high"];

export const SENSITIVITY_LEVEL_LABELS: Record<SensitivityLevel, string> = {
  low: "Low",
  balanced: "Balanced",
  high: "High",
};

export const SENSITIVITY_LEVEL_HINTS: Record<SensitivityLevel, string> = {
  low: "Only the strongest multi-signal moments.",
  balanced: "Engaging moments with solid supporting evidence.",
  high: "Cast the widest net, including medium-potential moments.",
};

/** Legacy numeric configs still map onto the three friendly levels. */
export function sensitivityFromNumeric(value: number | null | undefined): SensitivityLevel {
  if (typeof value !== "number" || !Number.isFinite(value)) return "balanced";
  if (value >= 0.75) return "high";
  if (value <= 0.25) return "low";
  return "balanced";
}

export function resolveSensitivityLevel(
  config: Pick<LiveConfig, "sensitivity" | "sensitivity_level"> | null | undefined,
): SensitivityLevel {
  const explicit = config?.sensitivity_level;
  if (explicit === "low" || explicit === "balanced" || explicit === "high") return explicit;
  return sensitivityFromNumeric(config?.sensitivity);
}

export const POTENTIAL_LABELS: Record<ClipPotential, string> = {
  high: "High potential",
  medium: "Medium potential",
  low: "Low potential",
};

export const POTENTIAL_TONES: Record<ClipPotential, Tone> = {
  high: "emerald",
  medium: "amber",
  low: "slate",
};

export function potentialLabel(value: ClipPotential | string | null | undefined): string | null {
  if (value === "high" || value === "medium" || value === "low") return POTENTIAL_LABELS[value];
  return null;
}

export function potentialTone(value: ClipPotential | string | null | undefined): Tone {
  if (value === "high" || value === "medium" || value === "low") return POTENTIAL_TONES[value];
  return "slate";
}

export const MANUAL_CLIP_DURATIONS = [30, 40, 60, 90] as const;

export const LIVE_CLIP_DURATION_DEFAULT = 50;

/** Stream-relative seconds rendered as a readable offset (1:02:03 / 12:03). */
export function formatOffset(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  return `${minutes}:${String(secs).padStart(2, "0")}`;
}

export function liveSessionTitle(session: LiveSession | null | undefined): string {
  if (!session) return "Live session";
  return session.stream_title || session.title || LIVE_PLATFORM_LABELS[session.platform as LivePlatform] || "Live session";
}

export function messagesPerSecond(stats: LiveStats | null | undefined): number {
  const value = stats?.messages_per_sec;
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function liveScoreLabel(score: number): string {
  if (score >= 85) return "Viral";
  if (score >= 70) return "Strong";
  if (score >= 50) return "Warm";
  return "Low";
}

/** Convert a chat series point count into a 0-100 bar height. */
export function chatBarHeight(messages: number, max: number): number {
  if (!Number.isFinite(messages) || messages <= 0) return 2;
  if (!Number.isFinite(max) || max <= 0) return 2;
  return Math.max(4, Math.round((messages / max) * 100));
}
