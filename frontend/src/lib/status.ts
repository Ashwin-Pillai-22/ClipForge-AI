import type {
  AutoProcessChannelStatus,
  AutoProcessClipStatus,
  AutoProcessStatus,
  ClipStatus,
  JobStatus,
  LiveBufferState,
  LiveChatStatus,
  LiveClipProcessingStatus,
  LiveClipStatus,
  LiveMomentStatus,
  LiveSessionStatus,
  ProjectStatus,
  PublishStatus,
} from "./types";

export type Tone = "violet" | "emerald" | "amber" | "rose" | "sky" | "slate";

export interface StatusMeta {
  label: string;
  tone: Tone;
  description?: string;
}

export const PROJECT_STATUS: Record<ProjectStatus, StatusMeta> = {
  DRAFT: { label: "Draft", tone: "slate", description: "Project created, no source yet" },
  UPLOADED: { label: "Uploaded", tone: "sky", description: "Source ready for analysis" },
  READY: { label: "Ready", tone: "emerald", description: "Clips available for review" },
  QUEUED: { label: "Queued", tone: "amber", description: "Waiting for the local worker" },
  ANALYZING: { label: "Analyzing", tone: "violet", description: "Probing media and preparing audio" },
  TRANSCRIBING: { label: "Transcribing", tone: "violet", description: "Whisper is producing a word-level transcript" },
  DETECTING_CLIPS: { label: "Detecting", tone: "violet", description: "The local LLM is finding highlight moments" },
  RANKING_CLIPS: { label: "Ranking", tone: "violet", description: "Scoring and de-duplicating clip candidates" },
  RENDERING: { label: "Rendering", tone: "amber", description: "FFmpeg is producing vertical MP4s" },
  PAUSED: { label: "Paused", tone: "amber", description: "Waiting for you to resume" },
  COMPLETED: { label: "Completed", tone: "emerald", description: "Pipeline finished" },
  FAILED: { label: "Failed", tone: "rose", description: "The job failed — inspect the log" },
  CANCELLED: { label: "Cancelled", tone: "slate", description: "Cancelled by the user" },
};

export const EDITING_STATUS: Record<string, StatusMeta> = {
  "Waiting for editing": { label: "Waiting for editing", tone: "slate" },
  Transcribing: { label: "Transcribing", tone: "violet" },
  Editing: { label: "Editing", tone: "violet" },
  Rendering: { label: "Rendering", tone: "amber" },
  "Ready to upload": { label: "Ready to upload", tone: "sky" },
  Uploading: { label: "Uploading", tone: "sky" },
  Published: { label: "Published", tone: "emerald" },
  Failed: { label: "Failed", tone: "rose" },
};

export function editingStatusMeta(status: string | null | undefined): StatusMeta {
  return EDITING_STATUS[status ?? ""] ?? { label: status ?? "Waiting for editing", tone: "slate" };
}

export const CLIP_STATUS: Record<ClipStatus, StatusMeta> = {
  SUGGESTED: { label: "Suggested", tone: "sky" },
  APPROVED: { label: "Approved", tone: "violet" },
  REJECTED: { label: "Rejected", tone: "slate" },
  RENDERING: { label: "Rendering", tone: "amber" },
  COMPLETED: { label: "Rendered", tone: "emerald" },
  FAILED: { label: "Render failed", tone: "rose" },
};

export const JOB_STATUS: Record<JobStatus, StatusMeta> = {
  QUEUED: { label: "Queued", tone: "amber" },
  ANALYZING: { label: "Analyzing", tone: "violet" },
  TRANSCRIBING: { label: "Transcribing", tone: "violet" },
  DETECTING_CLIPS: { label: "Detecting clips", tone: "violet" },
  RANKING_CLIPS: { label: "Ranking clips", tone: "violet" },
  RENDERING: { label: "Rendering", tone: "amber" },
  PAUSED: { label: "Paused", tone: "amber" },
  COMPLETED: { label: "Completed", tone: "emerald" },
  FAILED: { label: "Failed", tone: "rose" },
  CANCELLED: { label: "Cancelled", tone: "slate" },
};

export const ACTIVE_JOB_STATUSES: JobStatus[] = [
  "QUEUED",
  "ANALYZING",
  "TRANSCRIBING",
  "DETECTING_CLIPS",
  "RANKING_CLIPS",
  "RENDERING",
  "PAUSED",
];

export function isJobActive(status: JobStatus): boolean {
  return ACTIVE_JOB_STATUSES.includes(status);
}

export const ANALYSIS_STAGES: Array<{ status: JobStatus; label: string; detail: string }> = [
  { status: "ANALYZING", label: "Probe & audio", detail: "FFprobe metadata, audio extraction" },
  { status: "TRANSCRIBING", label: "Transcribe", detail: "Whisper word-level timestamps" },
  { status: "DETECTING_CLIPS", label: "Detect", detail: "Local LLM highlight detection" },
  { status: "RANKING_CLIPS", label: "Rank", detail: "Weighted scoring and de-duplication" },
];

export const RENDER_STAGES: Array<{ status: JobStatus; label: string; detail: string }> = [
  { status: "RENDERING", label: "Reframe & captions", detail: "Face tracking, ASS subtitles, FFmpeg encode" },
  { status: "COMPLETED", label: "Verify", detail: "ffprobe checks 1080×1920 H.264/AAC" },
];

export const SCORE_DIMENSIONS = [
  {
    key: "hook",
    label: "Hook strength",
    weight: 25,
    description: "Does the opening line stop the scroll?",
  },
  {
    key: "emotion",
    label: "Emotional pull",
    weight: 20,
    description: "Curiosity, tension, humor or surprise",
  },
  {
    key: "standalone",
    label: "Standalone clarity",
    weight: 20,
    description: "Makes sense without the full episode",
  },
  {
    key: "value",
    label: "Value density",
    weight: 15,
    description: "Actionable or insightful payoff",
  },
  {
    key: "story",
    label: "Story arc",
    weight: 10,
    description: "Setup → turn → resolution inside the clip",
  },
  {
    key: "pacing",
    label: "Pacing",
    weight: 10,
    description: "Tight delivery without dead air",
  },
] as const;

export const CAPTION_PRESET_NAMES: Record<string, string> = {
  modern_podcast: "Modern podcast",
  minimal: "Minimal",
  bold_viral: "Bold viral",
  cinematic: "Cinematic",
};

export interface MoodMeta {
  label: string;
  description: string;
  tone: Tone;
}

export const MOOD_META: Record<string, MoodMeta> = {
  exciting: { label: "Exciting / hype", description: "Bold, fast captions for reveals and high energy.", tone: "amber" },
  funny: { label: "Funny / comedy", description: "Bouncy captions with a bright, playful accent.", tone: "sky" },
  dramatic: { label: "Dramatic", description: "Cinematic serif captions with slow fades.", tone: "violet" },
  inspirational: { label: "Inspirational", description: "Confident, clean captions that lift the message.", tone: "emerald" },
  educational: { label: "Educational", description: "Calm, highly readable captions for explanations.", tone: "sky" },
  angry: { label: "Angry / intense", description: "Heavy uppercase captions with a red accent.", tone: "rose" },
  sad: { label: "Sad / emotional", description: "Soft serif captions with a violet accent.", tone: "violet" },
  conversational: { label: "Conversational", description: "Balanced word-by-word podcast captions.", tone: "slate" },
};

export const ANIMATION_NAMES: Record<string, string> = {
  auto: "Auto (from mood)",
  none: "None",
  fade: "Fade",
  scale: "Scale",
  bounce: "Bounce",
  slide: "Slide",
  shake: "Shake",
  pop: "Pop",
};

export const ASPECT_LABELS: Record<string, string> = {
  "9:16": "Vertical 9:16",
  "16:9": "Landscape 16:9",
  "1:1": "Square 1:1",
};

export const CLIP_CATEGORIES = [
  "insight",
  "story",
  "hot_take",
  "tutorial",
  "funny",
  "emotional",
  "debate",
  "highlight",
];

/* -------------------------------------------------------------------------- */
/* Publishing                                                                  */
/* -------------------------------------------------------------------------- */

export const PUBLISH_STATUS: Record<PublishStatus, StatusMeta> = {
  QUEUED: { label: "Queued", tone: "amber", description: "Waiting for a publishing worker" },
  UPLOADING: { label: "Uploading", tone: "violet", description: "Transferring the rendered MP4" },
  PROCESSING: { label: "Processing", tone: "sky", description: "The platform is processing the video" },
  PUBLISHED: { label: "Published", tone: "emerald", description: "Confirmed by the platform API" },
  FAILED: { label: "Failed", tone: "rose", description: "The platform rejected or the upload failed" },
  CANCELLED: { label: "Cancelled", tone: "slate", description: "Cancelled by the user" },
};

export const ACTIVE_PUBLISH_STATUSES: PublishStatus[] = ["QUEUED", "UPLOADING", "PROCESSING"];

export function isPublishActive(status: PublishStatus | undefined | null): boolean {
  return Boolean(status && ACTIVE_PUBLISH_STATUSES.includes(status));
}

/**
 * Sub-states reported by the publishing worker. The public PublishStatus stays
 * stable (queued/uploading/processing/…) while the stage explains what the
 * worker is doing right now, including retry and resume.
 */
export const PUBLISH_STAGE: Record<string, StatusMeta> = {
  STARTING: { label: "Starting", tone: "amber", description: "A worker claimed the job" },
  RESUMING: { label: "Resuming upload", tone: "sky", description: "Continuing from the last confirmed byte" },
  RETRY_WAIT: { label: "Connection interrupted — retrying", tone: "amber", description: "Waiting before the next attempt" },
  FINALIZING: { label: "Finalizing", tone: "violet", description: "Waiting for the platform to confirm the video" },
  DONE: { label: "Published", tone: "emerald", description: "Confirmed by the platform API" },
};

export function publishJobMeta(status: PublishStatus, stage?: string | null): StatusMeta {
  if (status === "FAILED") {
    return {
      label: "Action required",
      tone: "rose",
      description: "The upload failed permanently; check the error and retry or reconnect",
    };
  }
  if (status === "PUBLISHED") return PUBLISH_STATUS.PUBLISHED;
  if (isPublishActive(status) && stage && PUBLISH_STAGE[stage]) return PUBLISH_STAGE[stage];
  return PUBLISH_STATUS[status];
}

/* -------------------------------------------------------------------------- */
/* Auto process & publish                                                      */
/* -------------------------------------------------------------------------- */

export const AUTO_PROCESS_STATUS: Record<AutoProcessStatus, StatusMeta> = {
  QUEUED: { label: "Queued", tone: "amber", description: "Waiting for the local worker" },
  ANALYZING: { label: "Analyzing", tone: "violet", description: "Transcribing and detecting clips" },
  PROCESSING: { label: "Processing", tone: "sky", description: "Captions, rendering, metadata and publishing" },
  WAITING_APPROVAL: { label: "Waiting approval", tone: "amber", description: "Review the clips before publishing" },
  COMPLETED: { label: "Completed", tone: "emerald", description: "Every clip finished its configured path" },
  FAILED: { label: "Failed", tone: "rose", description: "The run could not finish; check per-clip errors" },
  CANCELLED: { label: "Cancelled", tone: "slate", description: "Cancelled by the user" },
};

export const AUTO_PROCESS_CLIP_STATUS: Record<AutoProcessClipStatus, StatusMeta> = {
  PENDING: { label: "Queued", tone: "slate", description: "Waiting for its render turn" },
  RENDERING: { label: "Rendering", tone: "violet", description: "FFmpeg is encoding the clip" },
  METADATA: { label: "Metadata", tone: "sky", description: "Generating per-platform SEO copy" },
  VALIDATION: { label: "Validating", tone: "sky", description: "Checking media compatibility" },
  WAITING_APPROVAL: { label: "Approval", tone: "amber", description: "Waiting for a human decision" },
  PUBLISHING: { label: "Publishing", tone: "violet", description: "Uploading to the selected platforms" },
  COMPLETED: { label: "Done", tone: "emerald", description: "Clip finished successfully" },
  FAILED: { label: "Failed", tone: "rose", description: "This clip failed; other clips continue" },
  CANCELLED: { label: "Cancelled", tone: "slate", description: "Cancelled by the user" },
};

export const AUTO_PROCESS_CHANNEL_STATUS: Record<AutoProcessChannelStatus, StatusMeta> = {
  PENDING: { label: "Pending", tone: "slate" },
  READY: { label: "Ready", tone: "sky" },
  RUNNING: { label: "Working", tone: "violet" },
  SAVED: { label: "Saved", tone: "emerald" },
  PUBLISHED: { label: "Published", tone: "emerald" },
  FAILED: { label: "Failed", tone: "rose" },
  SKIPPED: { label: "Skipped", tone: "slate" },
  DISABLED: { label: "Off", tone: "slate" },
};

export const ACTIVE_AUTO_PROCESS_STATUSES: AutoProcessStatus[] = [
  "QUEUED",
  "ANALYZING",
  "PROCESSING",
  "WAITING_APPROVAL",
];

export function isAutoProcessActive(status: AutoProcessStatus | undefined | null): boolean {
  return Boolean(status && ACTIVE_AUTO_PROCESS_STATUSES.includes(status));
}

/* -------------------------------------------------------------------------- */
/* Live clipping                                                               */
/* -------------------------------------------------------------------------- */

export const LIVE_SESSION_STATUS: Record<LiveSessionStatus, StatusMeta> = {
  CONNECTING: { label: "Connecting", tone: "amber", description: "Resolving the stream and starting FFmpeg" },
  CONNECTED: { label: "Live", tone: "rose", description: "Capture and chat monitoring are running" },
  PAUSED: { label: "Paused", tone: "amber", description: "Auto-clipping is paused; capture and chat stay live" },
  RECONNECTING: { label: "Reconnecting", tone: "amber", description: "The stream dropped; retrying automatically" },
  STOPPED: { label: "Stopped", tone: "slate", description: "Capture ended — saved clips remain available" },
  DISCONNECTED: { label: "Disconnected", tone: "slate", description: "The stream ended or was disconnected" },
  FAILED: { label: "Failed", tone: "rose", description: "The stream could not be captured" },
};

export const LIVE_CHAT_STATUS: Record<LiveChatStatus, StatusMeta> = {
  PENDING: { label: "Chat connecting", tone: "amber" },
  CONNECTING: { label: "Chat connecting", tone: "amber", description: "Opening the chat feed" },
  CONNECTED: { label: "Chat live", tone: "emerald", description: "Connected; waiting for messages" },
  RECEIVING: { label: "Chat receiving", tone: "emerald", description: "Messages are arriving in real time" },
  UNAVAILABLE: { label: "Chat unavailable", tone: "slate", description: "Manual clipping still works" },
  RECONNECTING: { label: "Chat reconnecting", tone: "amber" },
  ERROR: { label: "Chat error", tone: "rose" },
  STOPPED: { label: "Chat stopped", tone: "slate" },
};

export const LIVE_CLIP_STATUS: Record<LiveClipStatus, StatusMeta> = {
  PROCESSING: { label: "Preparing", tone: "violet", description: "Capturing, probing and transcribing the clip" },
  READY: { label: "Ready", tone: "emerald", description: "Available in the Live Clips library" },
  FAILED: { label: "Failed", tone: "rose", description: "Capture or preparation failed; retry is available" },
};

export const LIVE_PROCESSING_STATUS: Record<LiveClipProcessingStatus, StatusMeta> = {
  QUEUED: { label: "Queued", tone: "amber", description: "Waiting for the local worker" },
  ANALYZING: { label: "Analyzing", tone: "violet", description: "Probing media and generating a thumbnail" },
  TRANSCRIBING: { label: "Transcribing", tone: "violet", description: "Whisper is captioning the clip" },
  COMPLETED: { label: "Completed", tone: "emerald" },
  FAILED: { label: "Failed", tone: "rose" },
};

export const LIVE_MOMENT_STATUS: Record<LiveMomentStatus, StatusMeta> = {
  DETECTED: { label: "Detected", tone: "amber", description: "Chat spike above threshold" },
  PENDING: { label: "Pending", tone: "amber", description: "Waiting for post-event footage to buffer" },
  PROCESSING: { label: "Processing", tone: "violet", description: "Assembling the clip from buffered segments" },
  CLIPPED: { label: "Clipped", tone: "emerald", description: "Saved to the Live Clips library" },
  SKIPPED: { label: "Skipped", tone: "slate", description: "Skipped by the auto-clip settings" },
  DUPLICATE: { label: "Duplicate", tone: "slate", description: "Overlaps an existing clip" },
  FAILED: { label: "Failed", tone: "rose", description: "Clip capture failed" },
};

export const LIVE_BUFFER_STATE: Record<LiveBufferState, StatusMeta> = {
  initializing: { label: "Initializing", tone: "amber", description: "Starting FFmpeg and waiting for the first segment" },
  filling: { label: "Filling", tone: "amber", description: "Finalized segments are arriving" },
  ready: { label: "Ready", tone: "emerald", description: "The rolling buffer reached its target" },
  recovering: { label: "Recovering", tone: "sky", description: "The capture dropped and is being restarted" },
  error: { label: "Error", tone: "rose", description: "Capture stopped and needs a reconnect" },
};

export const ACTIVE_LIVE_SESSION_STATUSES: LiveSessionStatus[] = ["CONNECTING", "CONNECTED", "PAUSED", "RECONNECTING"];

export function isLiveSessionActive(status: LiveSessionStatus | string | undefined | null): boolean {
  return Boolean(status && ACTIVE_LIVE_SESSION_STATUSES.includes(status as LiveSessionStatus));
}

export function liveScoreTone(score: number): Tone {
  if (score >= 85) return "rose";
  if (score >= 70) return "amber";
  if (score >= 50) return "sky";
  return "slate";
}
