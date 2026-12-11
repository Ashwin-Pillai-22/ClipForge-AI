export type JobStatus =
  | "QUEUED"
  | "ANALYZING"
  | "TRANSCRIBING"
  | "DETECTING_CLIPS"
  | "RANKING_CLIPS"
  | "RENDERING"
  | "PAUSED"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type ProjectStatus =
  | "DRAFT"
  | "UPLOADED"
  | "READY"
  | JobStatus;

export type ClipStatus = "SUGGESTED" | "APPROVED" | "REJECTED" | "RENDERING" | "COMPLETED" | "FAILED";

export interface JobSummary {
  id: string;
  project_id: string;
  kind: "analyze" | "render" | string;
  status: JobStatus;
  stage: string;
  progress: number;
  message: string;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobLogEntry {
  at?: string;
  level?: string;
  message?: string;
  [key: string]: unknown;
}

export interface Job extends JobSummary {
  error_code: string | null;
  hint: string | null;
  logs: JobLogEntry[];
  payload_json: Record<string, unknown>;
  attempts: number;
  cancel_requested: boolean;
}

export interface JobList {
  items: Job[];
  total: number;
}

export interface Project {
  id: string;
  title: string;
  source_type: "upload" | "url" | string;
  source_url: string | null;
  original_filename: string | null;
  status: ProjectStatus;
  duration: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  audio_channels: number | null;
  sample_rate: number | null;
  has_audio: boolean;
  size_bytes: number | null;
  language: string | null;
  error: string | null;
  settings_json: Partial<AnalysisSettings>;
  created_at: string;
  updated_at: string;
  clip_count: number;
  approved_count: number;
  rendered_count: number;
  latest_job: JobSummary | null;
  thumbnail_url: string | null;
}

export interface ProjectList {
  items: Project[];
  total: number;
}

export type SensitivityLevel = "low" | "balanced" | "high";

/** How strongly a discovered moment is expected to perform. */
export type ClipPotential = "high" | "medium" | "low";

export interface AnalysisSettings {
  target_min_sec: number;
  target_max_sec: number;
  max_clips: number;
  language: string | null;
  style: "auto" | "podcast" | "interview" | "educational" | "entertainment";
  prompt: string | null;
  use_scene_detection: boolean;
  sensitivity_level?: SensitivityLevel;
}

export type MoodId =
  | "exciting"
  | "funny"
  | "dramatic"
  | "inspirational"
  | "educational"
  | "angry"
  | "sad"
  | "conversational";

export type CaptionAnimation = "none" | "fade" | "scale" | "bounce" | "slide" | "shake" | "pop";

export type AspectRatio = "9:16" | "16:9" | "1:1";

export type FacecamLayout = "auto" | "gameplay_facecam" | "gameplay_only" | "facecam_only" | "off";

export type FacecamPosition =
  | "auto"
  | "top-left"
  | "top-right"
  | "bottom-left"
  | "bottom-right"
  | "custom";

export type FacecamComposition =
  | "gameplay_facecam"
  | "gameplay_only"
  | "facecam_only"
  | "multi_region"
  | "unknown";

export interface FacecamRegion {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface FacecamCustomPosition {
  x: number;
  y: number;
}

export interface FacecamDetection {
  composition: FacecamComposition;
  detected: boolean;
  region: FacecamRegion | null;
  regions: Array<FacecamRegion & { confidence?: number; detection_rate?: number; face?: FacecamRegion }>;
  confidence: number;
  method: string;
  sampled_frames: number;
  detection_rate: number;
  width: number;
  height: number;
  duration: number;
  notes: string[];
  analyzed_at: string | null;
  version: string | null;
}

export interface FacecamSelection {
  layout: FacecamLayout;
  region: FacecamRegion | null;
  position: FacecamPosition;
  scale: number;
  custom: FacecamCustomPosition | null;
  source?: "auto" | "manual" | string | null;
  updated_at?: string | null;
}

export interface FacecamSelectionUpdate {
  layout?: FacecamLayout;
  region?: FacecamRegion | null;
  position?: FacecamPosition;
  scale?: number;
  custom?: FacecamCustomPosition | null;
}

export interface FacecamCrop extends FacecamRegion {
  normalized?: FacecamRegion;
}

export interface FacecamPlan {
  layout: string;
  available: boolean;
  source?: { width: number; height: number } | null;
  canvas?: { width: number; height: number } | null;
  canvas_aspect?: number | null;
  source_aspect?: number | null;
  base_crop?: FacecamCrop | null;
  facecam_crop?: FacecamCrop | null;
  overlay?: FacecamCrop | null;
  notes: string[];
}

export interface FacecamState {
  project_id: string;
  fingerprint: string;
  detection: FacecamDetection;
  selection: FacecamSelection;
  default_selection: FacecamSelection;
  plans: Record<string, FacecamPlan>;
  canvas: { width: number; height: number; aspect_ratio: AspectRatio; resolution: "720p" | "1080p" };
  aspect_ratio: AspectRatio;
  resolution: "720p" | "1080p";
  cached: boolean;
}

export type MetadataPlatform = "youtube_shorts" | "instagram_reels" | "tiktok";

export type MetadataStatus = "NONE" | "GENERATING" | "COMPLETED" | "FAILED";

export interface MetadataKeywords {
  primary: string[];
  secondary: string[];
  long_tail: string[];
}

export interface UploadMetadata {
  platform: MetadataPlatform;
  titles: string[];
  selected_title: number;
  description: string;
  tags: string[];
  keywords: MetadataKeywords;
  hashtags: string[];
  model: string | null;
  prompt_version: string;
  fingerprint: string;
  generated_at: string;
}

export interface MetadataResponse {
  clip_id: string;
  status: MetadataStatus;
  error: string | null;
  platform: MetadataPlatform;
  metadata: UploadMetadata | null;
  message: string;
}

export interface MetadataUpdate {
  titles?: string[];
  selected_title?: number;
  description?: string;
  tags?: string[];
  keywords?: MetadataKeywords;
  hashtags?: string[];
}

export type MoodMode = "auto" | "manual" | "off";

export interface MoodPalette {
  text: string;
  accent: string;
  outline: string;
  emphasis: string;
}

export interface ClipMood {
  mood: MoodId;
  secondary_mood: MoodId | null;
  confidence: number;
  recommended_style: RenderSettings["caption_preset"];
  emphasis_words: string[];
  emphasis_phrases: string[];
  animation: CaptionAnimation;
  palette: MoodPalette;
  reason: string;
  source: "llm" | "heuristic" | "manual";
  model: string | null;
  prompt_version: string;
  fingerprint: string;
  detected_at: string;
}

export interface RenderSettings {
  caption_preset: "modern_podcast" | "minimal" | "bold_viral" | "cinematic";
  caption_font: string;
  caption_size: number;
  caption_position: CaptionPosition;
  caption_margin_v: number;
  highlight_color: string;
  text_color: string;
  outline_color: string;
  outline_width: number;
  caption_background: "none" | "solid" | "semi";
  caption_background_color: string;
  caption_shadow: boolean;
  uppercase: boolean;
  word_pop: boolean;
  captions_enabled: boolean;
  mood_mode: MoodMode;
  mood_styling: boolean;
  caption_mood: MoodId | null;
  caption_animation: "auto" | CaptionAnimation;
  caption_mode: "word" | "sentence";
  emphasis_highlight: boolean;
  custom_caption_style: boolean;
  aspect_ratio: AspectRatio;
  reframe_mode: "auto" | "single" | "split" | "center";
  manual_focus_x: number | null;
  facecam_layout: FacecamLayout;
  facecam_region: FacecamRegion | null;
  facecam_position: FacecamPosition;
  facecam_scale: number | null;
  facecam_custom: FacecamCustomPosition | null;
  zoom: boolean;
  zoom_amount: number;
  normalize_audio: boolean;
  music_volume: number;
  music_track: string | null;
  output_resolution: "720p" | "1080p";
  video_crf: number | null;
}

export interface ScoreBreakdown {
  hook: number;
  emotion: number;
  standalone: number;
  value: number;
  story: number;
  pacing: number;
  composite: number;
}

export interface MomentDecision {
  signals?: Record<string, number>;
  score_adjustments?: Record<string, number>;
  penalty?: number;
  rejection_reasons?: string[];
  recommendation?: "keep" | "review" | "reject" | string;
  confidence?: number;
  summary?: string;
  features?: Record<string, unknown>;
}

export interface Clip {
  id: string;
  project_id: string;
  start: number;
  end: number;
  duration: number;
  title: string;
  hook: string | null;
  description: string | null;
  category: string | null;
  reason: string | null;
  transcript: string | null;
  opening_line: string | null;
  closing_line: string | null;
  scores_json: Partial<ScoreBreakdown> & Record<string, unknown>;
  composite_score: number;
  decision?: MomentDecision | null;
  warnings_json: string[];
  status: ClipStatus;
  potential?: ClipPotential | null;
  render_settings_json: Partial<RenderSettings>;
  mood_json: Partial<ClipMood>;
  upload_metadata_json: Partial<UploadMetadata> | null;
  metadata_status: MetadataStatus;
  metadata_error: string | null;
  metadata_platform: MetadataPlatform;
  metadata_updated_at: string | null;
  file_size: number | null;
  out_width: number | null;
  out_height: number | null;
  render_ms: number | null;
  render_error: string | null;
  rendered_at: string | null;
  created_at: string;
  updated_at: string;
  video_url: string | null;
  thumbnail_url: string | null;
  preview_url: string | null;
  editing_status: string;
  editing_preset: EditingPreset | null;
  publish_url: string | null;
  publish_error: string | null;
}

export interface ClipList {
  items: Clip[];
  total: number;
}

export interface ClipUpdate {
  title?: string;
  start?: number;
  end?: number;
  hook?: string;
  description?: string;
  category?: string;
  transcript?: string;
  render_settings?: RenderSettings;
}

export interface TranscriptWord {
  start: number;
  end: number;
  word: string;
  probability?: number;
}

export interface TranscriptSegment {
  id: number;
  start: number;
  end: number;
  text: string;
  speaker: string | null;
  words: TranscriptWord[];
}

export interface Transcript {
  project_id: string;
  language: string | null;
  language_probability: number | null;
  duration: number | null;
  model: string | null;
  segments: TranscriptSegment[];
  words: TranscriptWord[];
  word_count: number;
}

export interface ExportItem {
  clip_id: string;
  project_id: string;
  project_title: string;
  title: string;
  filename: string;
  duration: number;
  width: number | null;
  height: number | null;
  file_size: number | null;
  rendered_at: string | null;
  video_url: string;
  thumbnail_url: string | null;
  download_url: string;
  is_live: boolean;
  editing_status: string;
  editing_preset: EditingPreset | null;
  publish_url: string | null;
  publish_error: string | null;
}

export interface ExportList {
  items: ExportItem[];
  total: number;
  total_bytes: number;
}

export interface Stats {
  projects: number;
  videos_processed: number;
  total_video_seconds: number;
  clips_generated: number;
  clips_rendered: number;
  render_seconds: number;
  active_jobs: number;
}

export interface CapabilityStatus {
  available: boolean;
  detail: string;
}

export interface WhisperCapability {
  installed: boolean;
  model: string;
  device: string;
  compute_type: string;
  cuda_devices: number;
  detail: string;
}

export interface LLMCapability {
  provider: string;
  model: string;
  healthy: boolean;
  message: string;
}

export interface StorageCapability {
  root: string;
  free_bytes: number;
  total_bytes: number;
}

export interface CaptionPreset {
  id: RenderSettings["caption_preset"];
  name: string;
  description: string;
}

export interface SystemCapabilities {
  ffmpeg: CapabilityStatus;
  ffprobe: CapabilityStatus;
  whisper: WhisperCapability;
  llm: LLMCapability;
  storage: StorageCapability;
  caption_presets: CaptionPreset[];
  fonts: string[];
  moods: Array<{ id: MoodId; name: string; description: string }>;
  animations: CaptionAnimation[];
  aspect_ratios: AspectRatio[];
  limits: {
    max_upload_mb: number;
    max_video_duration_sec: number;
    min_video_duration_sec: number;
    allowed_extensions: string[];
    target_clip_min_sec: number;
    target_clip_max_sec: number;
    max_candidates: number;
    render_fps: number;
    render_crf: number;
  };
  setup_hints: string[];
}

export interface MusicTrack {
  name: string;
  size: number;
}

export interface Health {
  status: "ok" | "degraded";
  app: string;
  version: string;
  env: string;
  database: { ok: boolean; error: string | null };
  worker: { running: boolean; current_job_id: string | null };
  ffmpeg: boolean;
  ffprobe: boolean;
}

export interface JobCreateResponse {
  job: Job;
  message: string;
}

export interface ClipStatusResponse {
  clip: Clip;
  message: string;
}

/* -------------------------------------------------------------------------- */
/* Publishing                                                                  */
/* -------------------------------------------------------------------------- */

export type SocialPlatform = "youtube" | "instagram";

export type PublishStatus = "QUEUED" | "UPLOADING" | "PROCESSING" | "PUBLISHED" | "FAILED" | "CANCELLED";

export type YouTubePrivacy = "private" | "unlisted" | "public";

export interface Account {
  platform: SocialPlatform;
  connected: boolean;
  configured: boolean;
  username: string | null;
  display_name: string | null;
  avatar_url: string | null;
  platform_user_id: string | null;
  account_type: string | null;
  scopes: string[];
  expires_at: string | null;
  expires_in_sec: number | null;
  connected_at: string | null;
  status: string | null;
  last_error: string | null;
  setup_hint: string;
  required_scopes: string[];
}

export interface AccountsResponse {
  items: Account[];
  public_base_url: string;
  public_base_url_configured: boolean;
  instagram_media_ready: boolean;
  frontend_base_url: string;
}

export interface ConnectResponse {
  platform: SocialPlatform;
  authorize_url: string | null;
  configured: boolean;
  message: string;
}

export interface YouTubeMetadata {
  title: string;
  display_title?: string;
  description: string;
  tags: string[];
  category_id: string;
  privacy_status: YouTubePrivacy;
  made_for_kids: boolean;
  use_custom_thumbnail: boolean;
}

export interface InstagramMetadata {
  caption: string;
  display_title?: string;
  hashtags: string[];
  mentions: string[];
  share_to_feed: boolean;
}

export interface PublishRequest {
  platforms: SocialPlatform[];
  youtube?: YouTubeMetadata | null;
  instagram?: InstagramMetadata | null;
  confirm_public?: boolean;
}

export interface Compatibility {
  platform: SocialPlatform;
  ok: boolean;
  errors: string[];
  warnings: string[];
  width: number | null;
  height: number | null;
  duration: number | null;
  fps: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  size_bytes: number | null;
  aspect_ratio: number | null;
}

export interface PublishJob {
  id: string;
  clip_id: string;
  project_id: string | null;
  project_title: string | null;
  clip_title: string;
  clip_thumbnail_url: string | null;
  clip_video_url: string | null;
  platform: SocialPlatform;
  status: PublishStatus;
  stage: string;
  progress: number;
  message: string;
  account_id: string | null;
  account_username: string | null;
  account_display_name: string | null;
  account_avatar_url: string | null;
  account_label: string;
  metadata: Record<string, unknown>;
  display_title: string | null;
  editing_preset: EditingPreset | null;
  remote_id: string | null;
  remote_url: string | null;
  error: string | null;
  error_code: string | null;
  hint: string | null;
  attempts: number;
  retry_count: number;
  max_attempts: number;
  cancel_requested: boolean;
  can_retry: boolean;
  can_cancel: boolean;
  next_attempt_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  published_at: string | null;
}

export interface PublishList {
  items: PublishJob[];
  total: number;
}

export interface PublishResponse {
  items: PublishJob[];
  message: string;
}

export interface PublishDefaults {
  clip_id: string;
  project_id: string;
  project_title: string;
  clip_title: string;
  clip_duration: number;
  thumbnail_url: string | null;
  custom_thumbnail_url: string | null;
  video_url: string | null;
  rendered: boolean;
  render_fingerprint: string;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  accounts: Account[];
  youtube: YouTubeMetadata;
  instagram: InstagramMetadata;
  youtube_compatibility: Compatibility;
  instagram_compatibility: Compatibility;
  youtube_categories: Array<{ id: string; label: string }>;
  public_base_url_configured: boolean;
  instagram_media_ready: boolean;
  existing_jobs: PublishJob[];
  warnings: string[];
}

/* -------------------------------------------------------------------------- */
/* Auto process & publish                                                      */
/* -------------------------------------------------------------------------- */

export type AutoProcessStatus =
  | "QUEUED"
  | "ANALYZING"
  | "PROCESSING"
  | "WAITING_APPROVAL"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type AutoProcessClipStatus =
  | "PENDING"
  | "RENDERING"
  | "METADATA"
  | "VALIDATION"
  | "WAITING_APPROVAL"
  | "PUBLISHING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type AutoProcessChannelStatus =
  | "PENDING"
  | "READY"
  | "RUNNING"
  | "SAVED"
  | "PUBLISHED"
  | "FAILED"
  | "SKIPPED"
  | "DISABLED";

export type CaptionAnimationStyle =
  | "word_highlight"
  | "karaoke"
  | "pop_up"
  | "static"
  | "dynamic_emphasis";

export type CaptionBackground = "none" | "solid" | "semi";
export type CaptionPosition = "top" | "lower_middle" | "middle" | "bottom";
export type EditingPreset = "viral_shorts" | "gaming" | "podcast" | "minimal" | "custom";
export type UploadDestination = "shorts" | "regular";

export type AutoProcessPublishMode = "save_only" | "publish";

export interface AutoProcessCaptionConfig {
  enabled: boolean;
  preset: RenderSettings["caption_preset"];
  animation: CaptionAnimationStyle;
  font: string;
  size: number;
  text_color: string;
  highlight_color: string;
  position: CaptionPosition;
  background: CaptionBackground;
  background_color: string;
  outline: boolean;
  outline_color: string;
  outline_width: number;
  shadow: boolean;
  uppercase: boolean;
}

export interface AutoProcessRenderConfig {
  resolution: "720p" | "1080p";
  aspect_ratio: AspectRatio | null;
  video_format: "mp4";
  quality: number;
  music_track: string | null;
  music_volume: number;
  burn_captions: boolean;
  remove_dead_air?: boolean;
  dead_air_threshold_sec?: number;
  facecam_enabled?: boolean;
  facecam_layout?: RenderSettings["facecam_layout"];
  facecam_position?: RenderSettings["facecam_position"];
  zoom?: boolean;
  zoom_amount?: number;
  normalize_audio?: boolean;
}

export interface AutoProcessYouTubeConfig {
  enabled: boolean;
  account_id: string | null;
  title: string;
  description: string;
  tags: string[];
  keywords: string[];
  visibility: YouTubePrivacy;
  made_for_kids: boolean;
  category_id: string;
  use_custom_thumbnail: boolean;
  destination?: UploadDestination;
  auto_metadata?: boolean;
}

export interface AutoProcessInstagramConfig {
  enabled: boolean;
  account_id: string | null;
  caption: string;
  hashtags: string[];
  mentions: string[];
  share_to_feed: boolean;
}

export interface AutoProcessPublishingConfig {
  mode: AutoProcessPublishMode;
  require_approval: boolean;
  confirm_public: boolean;
}

export interface AutoProcessConfig {
  caption: AutoProcessCaptionConfig;
  render: AutoProcessRenderConfig;
  youtube: AutoProcessYouTubeConfig;
  instagram: AutoProcessInstagramConfig;
  publishing: AutoProcessPublishingConfig;
  clip_ids: string[];
  max_clips: number;
  editing_preset?: EditingPreset;
}

export interface AutoEditSettings {
  auto_edit_enabled: boolean;
  auto_upload_enabled: boolean;
  output_format: "9:16" | "16:9";
  upload_destination: UploadDestination;
  preset: EditingPreset;
  allow_public_uploads: boolean;
  config: AutoProcessConfig;
  youtube_connected: boolean;
  updated_at: string | null;
}

export interface AutoEditSettingsUpdate {
  auto_edit_enabled?: boolean;
  auto_upload_enabled?: boolean;
  output_format?: "9:16" | "16:9";
  upload_destination?: UploadDestination;
  preset?: EditingPreset;
  allow_public_uploads?: boolean;
  config?: AutoProcessConfig;
}

export interface AutoProcessClip {
  id: string;
  run_id: string;
  clip_id: string;
  position: number;
  clip_title: string;
  clip_duration: number;
  clip_thumbnail_url: string | null;
  clip_video_url: string | null;
  status: AutoProcessClipStatus;
  stage: string;
  progress: number;
  message: string;
  error: string | null;
  error_code: string | null;
  hint: string | null;
  caption_status: AutoProcessChannelStatus;
  render_status: AutoProcessChannelStatus;
  metadata_status: AutoProcessChannelStatus;
  youtube_status: AutoProcessChannelStatus;
  instagram_status: AutoProcessChannelStatus;
  render_job_id: string | null;
  youtube_job_id: string | null;
  instagram_job_id: string | null;
  youtube_metadata: Partial<YouTubeMetadata>;
  instagram_metadata: Partial<InstagramMetadata>;
  render_settings: Partial<RenderSettings>;
  attempts: number;
  can_retry: boolean;
  can_rerender: boolean;
  can_edit_metadata: boolean;
  can_publish: boolean;
  can_approve: boolean;
  approved_at: string | null;
  published_at: string | null;
  finished_at: string | null;
}

export interface AutoProcessRun {
  id: string;
  project_id: string;
  project_title: string;
  status: AutoProcessStatus;
  stage: string;
  progress: number;
  message: string;
  error: string | null;
  error_code: string | null;
  hint: string | null;
  config: AutoProcessConfig;
  summary: {
    total?: number;
    completed?: number;
    failed?: number;
    cancelled?: number;
    waiting_approval?: number;
    youtube_published?: number;
    instagram_published?: number;
    saved?: number;
    errors?: Array<{ clip_id: string; message: string }>;
  };
  total_clips: number;
  completed_clips: number;
  failed_clips: number;
  cancel_requested: boolean;
  clips: AutoProcessClip[];
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AutoProcessRunList {
  items: AutoProcessRun[];
  total: number;
}

/* -------------------------------------------------------------------------- */
/* Live clipping                                                               */
/* -------------------------------------------------------------------------- */

export type LivePlatform = "youtube" | "twitch" | "hls";

export type LiveSessionStatus =
  | "CONNECTING"
  | "CONNECTED"
  | "PAUSED"
  | "RECONNECTING"
  | "STOPPED"
  | "DISCONNECTED"
  | "FAILED";

export type LiveChatStatus =
  | "PENDING"
  | "CONNECTING"
  | "CONNECTED"
  | "RECEIVING"
  | "UNAVAILABLE"
  | "RECONNECTING"
  | "ERROR"
  | "STOPPED";

export type LiveClipStatus = "PROCESSING" | "READY" | "FAILED";

export type LiveClipProcessingStatus = "QUEUED" | "ANALYZING" | "TRANSCRIBING" | "COMPLETED" | "FAILED";

export type LiveMomentStatus =
  | "DETECTED"
  | "PENDING"
  | "PROCESSING"
  | "CLIPPED"
  | "SKIPPED"
  | "DUPLICATE"
  | "FAILED";

export type LiveBufferState = "initializing" | "filling" | "ready" | "recovering" | "error";

export interface LiveConfig {
  auto_clip: boolean;
  pre_event_sec: number;
  post_event_sec: number;
  min_viral_score: number;
  sensitivity: number;
  /** Optional friendly level; legacy sessions may only carry numeric sensitivity. */
  sensitivity_level?: SensitivityLevel;
  segment_sec: number;
  buffer_seconds: number;
  cooldown_sec: number;
  merge_sec: number;
}

export interface LiveStats {
  chat_available?: boolean;
  chat_note?: string | null;
  platform_label?: string;
  total_messages?: number;
  messages_per_sec?: number;
  unique_participants?: number;
  current_score?: number;
  peak_score?: number;
  spike_count?: number;
  chat_status?: LiveChatStatus | string;
  clip_count?: number;
  moment_count?: number;
  reconnects?: number;
  auto_clip?: boolean;
  clip_queue_depth?: number;
  clip_queue_dropped?: number;
  last_moment_to_clip_ms?: number | null;
  avg_moment_to_clip_ms?: number | null;
  last_transcription_ms?: number | null;
  transcript_cache_hits?: number;
  signal_sample_ms?: number;
  latest_media_signals?: Record<string, number>;
  capture_active?: boolean;
  alive?: boolean;
  segments?: number;
  complete_segments?: number;
  earliest?: number | null;
  latest?: number | null;
  buffer_seconds?: number;
  available_seconds?: number;
  target_seconds?: number;
  buffer_state?: LiveBufferState | string;
  progress?: number;
  stalled_for?: number | null;
  transcode?: boolean;
  restarts?: number;
  error?: string | null;
  [key: string]: unknown;
}

export interface LiveSession {
  id: string;
  user_id: string;
  url: string;
  platform: LivePlatform | string;
  title: string;
  stream_title: string;
  thumbnail_url: string | null;
  preview_url: string | null;
  status: LiveSessionStatus | string;
  chat_status: LiveChatStatus | string;
  chat_error: string | null;
  error: string | null;
  error_code: string | null;
  hint: string | null;
  config_json: Partial<LiveConfig>;
  stats_json: LiveStats;
  duration: number;
  started_at: string | null;
  ended_at: string | null;
  last_heartbeat_at: string | null;
  created_at: string;
  updated_at: string;
  active: boolean;
  preview_kind: "iframe" | "video" | "none";
  chat_available: boolean;
  chat_note: string | null;
}

export interface LiveSessionList {
  items: LiveSession[];
  total: number;
}

export interface LiveSessionCreate {
  url: string;
  platform?: LivePlatform | null;
  config?: Partial<LiveConfig>;
}

export interface LiveSessionUpdate {
  title?: string;
  config?: Partial<LiveConfig>;
}

export interface LiveChatPoint {
  at: number;
  messages: number;
  score: number;
}

export interface LiveEvent {
  id: string;
  session_id: string;
  at: number;
  author: string;
  message: string;
  kind: string;
  emojis_json: string[];
  score: number;
  created_at: string;
}

export interface LiveMoment {
  id: string;
  session_id: string;
  at: number;
  window_start: number;
  window_end: number;
  score: number;
  potential?: ClipPotential | null;
  signals_json: Record<string, unknown>;
  reason: string | null;
  error: string | null;
  keywords_json: string[];
  message_count: number;
  participant_count: number;
  status: LiveMomentStatus | string;
  live_clip_id: string | null;
  created_at: string;
}

export interface LiveClip {
  id: string;
  session_id: string;
  project_id: string;
  clip_id: string;
  title: string;
  platform: LivePlatform | string;
  stream_title: string;
  source_url: string;
  mode: "auto" | "manual" | string;
  start_offset: number;
  end_offset: number;
  duration: number;
  viral_score: number;
  potential?: ClipPotential | null;
  reason: string | null;
  signals_json: Record<string, unknown>;
  status: LiveClipStatus | string;
  processing_status: LiveClipProcessingStatus | string;
  processing_error: string | null;
  thumbnail_url: string | null;
  video_url: string | null;
  download_url: string;
  rendered_video_url: string | null;
  clip_status: string | null;
  render_status: string | null;
  render_error: string | null;
  size_bytes: number | null;
  width: number | null;
  height: number | null;
  editing_status: string;
  editing_preset: EditingPreset | null;
  publish_url: string | null;
  publish_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface LiveClipList {
  items: LiveClip[];
  total: number;
}

export interface LiveDashboard {
  session: LiveSession;
  chat_series: LiveChatPoint[];
  recent_events: LiveEvent[];
  moments: LiveMoment[];
  clips: LiveClip[];
}

export interface LivePlatformInfo {
  id: LivePlatform;
  label: string;
  available: boolean;
  chat_available: boolean;
  requires_credentials: boolean;
  note: string;
}

export interface LivePlatforms {
  items: LivePlatformInfo[];
  ffmpeg: boolean;
  ffprobe: boolean;
  youtube_connected: boolean;
  twitch_chat: boolean;
  hls_supported: boolean;
  max_sessions: number;
  notes: string[];
}

export interface ManualLiveClipRequest {
  duration_sec?: number | null;
  end_offset?: number | null;
}

export interface ClipLiveMomentRequest {
  pre_event_sec?: number | null;
  post_event_sec?: number | null;
}
