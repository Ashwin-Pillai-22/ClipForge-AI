import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Check,
  Crop,
  Download,
  Film,
  Maximize2,
  Minimize2,
  Music,
  Palette,
  Play,
  RefreshCw,
  RotateCcw,
  Save,
  Scissors,
  Send,
  Settings2,
  SlidersHorizontal,
  Sparkles,
  Type,
  Upload,
  Volume2,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { ASPECT_DIMS, primaryFontName, resolveCaptionStyle } from "../lib/captionStyle";
import { errorMessage } from "../lib/errors";
import { cn, formatDuration, formatTimecode, formatScore } from "../lib/format";
import {
  canvasForAspect,
  computePlans,
  defaultPosition,
  resolveFacecamCardLayout,
  resolveFacecamSelection,
} from "../lib/facecam";
import {
  useCapabilities,
  useClip,
  useMusic,
  useProject,
  useProjectClips,
  useProjectFacecam,
  useProjects,
  useTranscript,
} from "../lib/queries";
import { ANIMATION_NAMES, ASPECT_LABELS, CAPTION_PRESET_NAMES, CLIP_CATEGORIES, MOOD_META } from "../lib/status";
import type { AspectRatio, CaptionAnimation, ClipMood, MoodId, RenderSettings, TranscriptWord } from "../lib/types";
import { CaptionOverlay } from "../components/CaptionOverlay";
import { ClipPreviewStage } from "../components/ClipPreviewStage";
import { FacecamEditorControl } from "../components/FacecamLayoutSelector";
import { ClipStatusBadge } from "../components/StatusBadges";
import { PublishDialog } from "../components/PublishDialog";
import { UploadMetadataPanel } from "../components/UploadMetadataPanel";
import { useToast } from "../components/Toasts";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  IconButton,
  Input,
  PageHeader,
  SegmentedControl,
  Select,
  Skeleton,
  Slider,
  Toggle,
} from "../components/ui";

const DEFAULT_RENDER: RenderSettings = {
  caption_preset: "modern_podcast",
  caption_font: "Arial",
  caption_size: 62,
  caption_position: "bottom",
  caption_margin_v: 260,
  highlight_color: "#8B5CF6",
  text_color: "#FFFFFF",
  outline_color: "#000000",
  outline_width: 4,
  caption_background: "none",
  caption_background_color: "#000000",
  caption_shadow: true,
  uppercase: false,
  word_pop: true,
  captions_enabled: true,
  mood_mode: "auto",
  mood_styling: true,
  caption_mood: null,
  caption_animation: "auto",
  caption_mode: "word",
  emphasis_highlight: true,
  custom_caption_style: false,
  aspect_ratio: "9:16",
  reframe_mode: "auto",
  manual_focus_x: null,
  facecam_layout: "auto",
  facecam_region: null,
  facecam_position: "auto",
  facecam_scale: null,
  facecam_custom: null,
  zoom: false,
  zoom_amount: 0.04,
  normalize_audio: true,
  music_volume: 0.12,
  music_track: null,
  output_resolution: "1080p",
  video_crf: null,
};

const ASPECT_CANVAS: Record<AspectRatio, string> = {
  "9:16": "1080×1920",
  "16:9": "1920×1080",
  "1:1": "1080×1080",
};

const ASPECT_OPTIONS: Array<{ value: AspectRatio; label: string }> = [
  { value: "9:16", label: "9:16" },
  { value: "16:9", label: "16:9" },
  { value: "1:1", label: "1:1" },
];

function mergeSettings(raw: Partial<RenderSettings> | undefined): RenderSettings {
  return { ...DEFAULT_RENDER, ...(raw ?? {}) };
}

function ColorField({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[10px] font-medium text-zinc-400">{label}</span>
      <span className="flex items-center gap-2 rounded-lg border border-white/10 bg-ink-900/80 p-1.5">
        <input
          type="color"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className="h-7 w-9 cursor-pointer rounded border-0 bg-transparent p-0"
          aria-label={label}
        />
        <span className="font-mono text-[10px] uppercase text-zinc-400">{value}</span>
      </span>
    </label>
  );
}

function MoodPanel({
  settings,
  mood,
  moods,
  animations,
  onChange,
  onRedetect,
  redetecting,
}: {
  settings: RenderSettings;
  mood: Partial<ClipMood> | null | undefined;
  moods: Array<{ id: MoodId; name: string; description: string }>;
  animations: CaptionAnimation[];
  onChange: (patch: Partial<RenderSettings>) => void;
  onRedetect: () => void;
  redetecting: boolean;
}) {
  const detectedMood = (mood?.mood ?? undefined) as MoodId | undefined;
  const activeMood = settings.mood_mode === "manual" ? (settings.caption_mood ?? undefined) : detectedMood;
  const meta = activeMood ? MOOD_META[activeMood] : undefined;
  const sourceLabel =
    settings.mood_mode === "manual"
      ? "manual"
      : mood?.source === "llm"
        ? "AI detected"
        : mood?.source === "heuristic"
          ? "heuristic estimate"
          : "not detected";
  const confidence = typeof mood?.confidence === "number" ? Math.round(mood.confidence * 100) : null;
  const moodChoices = moods.length
    ? moods
    : (Object.keys(MOOD_META) as MoodId[]).map((id) => ({ id, name: MOOD_META[id].label, description: MOOD_META[id].description }));
  const animationChoices: Array<"auto" | CaptionAnimation> = [
    "auto",
    ...(animations.length ? animations : (Object.keys(ANIMATION_NAMES).filter((key) => key !== "auto") as CaptionAnimation[])),
  ];

  return (
    <Card className="p-4">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Sparkles className="h-4 w-4 text-violet-300" />
        <span className="font-display text-sm font-semibold text-white">Mood-aware captions</span>
        {meta ? (
          <Badge tone={meta.tone} dot>
            {meta.label}
          </Badge>
        ) : (
          <Badge tone="slate">no mood detected</Badge>
        )}
        <span className="ml-auto text-[10px] text-zinc-600">
          {sourceLabel}
          {confidence != null ? ` · ${confidence}%` : ""}
        </span>
      </div>

      <Toggle
        checked={settings.captions_enabled}
        onChange={(checked) => onChange({ captions_enabled: checked })}
        label="Animated captions"
        description="Burn word-by-word ASS captions into the render. Turn off for a clean video."
      />

      <div className="mt-3">
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-zinc-300">Mood source</span>
          {settings.mood_mode === "auto" ? (
            <Button
              size="sm"
              variant="ghost"
              icon={<RefreshCw className="h-3.5 w-3.5" />}
              loading={redetecting}
              onClick={onRedetect}
            >
              Re-detect
            </Button>
          ) : null}
        </div>
        <SegmentedControl
          options={[
            { value: "auto", label: "Auto" },
            { value: "manual", label: "Manual" },
            { value: "off", label: "Off" },
          ]}
          value={settings.mood_mode}
          onChange={(value) => {
            if (value === "manual") {
              onChange({
                mood_mode: "manual",
                caption_mood: settings.caption_mood ?? detectedMood ?? "conversational",
                custom_caption_style: false,
              });
            } else if (value === "auto") {
              onChange({ mood_mode: "auto", caption_mood: null });
            } else {
              onChange({ mood_mode: "off", caption_mood: null });
            }
          }}
          className="w-full"
        />
        {settings.mood_mode === "auto" ? (
          <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
            {meta
              ? `${meta.description}${mood?.reason ? ` ${mood.reason}` : ""}`
              : "No mood has been detected for this clip yet. Captions fall back to the selected preset."}
          </p>
        ) : settings.mood_mode === "manual" ? (
          <div className="mt-2">
            <Field label="Mood">
              <Select
                value={settings.caption_mood ?? "conversational"}
                onChange={(event) => onChange({ caption_mood: event.target.value as MoodId, mood_mode: "manual" })}
              >
                {moodChoices.map((choice) => (
                  <option key={choice.id} value={choice.id}>
                    {choice.name}
                  </option>
                ))}
              </Select>
            </Field>
            <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
              {moodChoices.find((choice) => choice.id === settings.caption_mood)?.description ?? "Manual mood override."}
            </p>
          </div>
        ) : (
          <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
            Mood styling is off. Captions use the selected preset and manual typography only.
          </p>
        )}
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <Field label="Animation">
          <Select
            value={settings.caption_animation}
            onChange={(event) => onChange({ caption_animation: event.target.value as "auto" | CaptionAnimation })}
          >
            {animationChoices.map((value) => (
              <option key={value} value={value}>
                {ANIMATION_NAMES[value] ?? value}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Reveal">
          <SegmentedControl
            options={[
              { value: "word", label: "Word" },
              { value: "sentence", label: "Sentence" },
            ]}
            value={settings.caption_mode}
            onChange={(value) => onChange({ caption_mode: value })}
            className="w-full"
          />
        </Field>
      </div>

      <div className="mt-3">
        <div className="mb-1.5 text-xs font-medium text-zinc-300">Aspect ratio</div>
        <SegmentedControl
          options={ASPECT_OPTIONS}
          value={settings.aspect_ratio}
          onChange={(value) => onChange({ aspect_ratio: value })}
          className="w-full"
        />
        <p className="mt-1.5 text-[11px] text-zinc-500">
          {ASPECT_CANVAS[settings.aspect_ratio]} · {ASPECT_LABELS[settings.aspect_ratio]}
        </p>
      </div>

      <div className="mt-3">
        <Toggle
          checked={settings.emphasis_highlight}
          onChange={(checked) => onChange({ emphasis_highlight: checked })}
          label="Emphasis words"
          description="Colour the words and phrases the mood detector marked as important."
        />
      </div>

      {settings.custom_caption_style ? (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2">
          <span className="text-[11px] leading-relaxed text-amber-200/90">
            Manual typography is overriding the mood package.
          </span>
          <Button size="sm" variant="ghost" onClick={() => onChange({ custom_caption_style: false })}>
            Use mood style
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

function CaptionPanel({
  settings,
  fonts,
  mood,
  moodActive,
  onChange,
}: {
  settings: RenderSettings;
  fonts: string[];
  mood: Partial<ClipMood> | null | undefined;
  moodActive: boolean;
  onChange: (patch: Partial<RenderSettings>) => void;
}) {
  const resolved = resolveCaptionStyle(settings, mood);
  const resolvedFont = primaryFontName(resolved.font);

  // Any manual typography or colour change takes ownership from the preset or
  // mood package. Seed the manual fields from the resolved style first so the
  // preview never jumps when the override starts (e.g. size 64 -> 62).
  const styleChange = (patch: Partial<RenderSettings>) => {
    if (settings.custom_caption_style) {
      onChange({ ...patch, custom_caption_style: true });
      return;
    }
    onChange({
      caption_font: fonts.includes(resolvedFont) ? resolvedFont : settings.caption_font,
      caption_size: resolved.size,
      caption_position: resolved.position,
      caption_margin_v: resolved.marginV,
      text_color: resolved.textColor,
      highlight_color: resolved.highlightColor,
      outline_color: resolved.outlineColor,
      outline_width: resolved.outlineWidth,
      uppercase: resolved.uppercase,
      ...patch,
      custom_caption_style: true,
    });
  };
  const presetActive = settings.mood_mode === "off";

  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center gap-2">
        <Type className="h-4 w-4 text-violet-300" />
        <span className="font-display text-sm font-semibold text-white">Caption typography</span>
        <span className="ml-auto text-[10px] text-zinc-600">ASS word-by-word</span>
      </div>

      {moodActive ? (
        <p className="mb-3 rounded-lg border border-violet-500/20 bg-violet-500/[0.06] px-3 py-2 text-[11px] leading-relaxed text-violet-200/80">
          Mood styling is active. Typography follows the detected mood; editing anything below switches to a manual override.
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-2">
        {(Object.keys(CAPTION_PRESET_NAMES) as Array<RenderSettings["caption_preset"]>).map((preset) => (
          <button
            key={preset}
            type="button"
            onClick={() =>
              onChange({ caption_preset: preset, mood_mode: "off", caption_mood: null, custom_caption_style: false })
            }
            className={cn(
              "rounded-xl border px-3 py-2 text-left transition",
              presetActive && settings.caption_preset === preset
                ? "border-violet-500/50 bg-violet-500/[0.1]"
                : "border-white/[0.07] bg-ink-900/40 hover:border-white/15",
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold text-zinc-200">{CAPTION_PRESET_NAMES[preset]}</span>
              {presetActive && settings.caption_preset === preset ? <Check className="h-3 w-3 text-violet-300" /> : null}
            </div>
            <div className="mt-1 flex gap-0.5" aria-hidden>
              {[0, 1, 2].map((index) => (
                <span
                  key={index}
                  className={cn(
                    "h-1.5 flex-1 rounded-full",
                    preset === "bold_viral" && "bg-amber-400/70",
                    preset === "modern_podcast" && "bg-violet-400/70",
                    preset === "minimal" && "bg-zinc-400/50",
                    preset === "cinematic" && "bg-orange-300/50",
                  )}
                  style={{ opacity: 1 - index * 0.22 }}
                />
              ))}
            </div>
          </button>
        ))}
      </div>
      <p className="mt-2 text-[10px] leading-relaxed text-zinc-600">
        Choosing a preset switches mood styling off so the preset is applied exactly as designed.
      </p>

      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <Field label="Font">
          <Select
            value={settings.custom_caption_style ? settings.caption_font : resolvedFont}
            onChange={(event) => styleChange({ caption_font: event.target.value })}
          >
            {[...new Set([settings.caption_font, resolvedFont, ...fonts])].map((font) => (
              <option key={font} value={font}>
                {font}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Position">
          <SegmentedControl
            options={[
              { value: "top", label: "Top" },
              { value: "middle", label: "Middle" },
              { value: "bottom", label: "Bottom" },
            ]}
            value={resolved.position}
            onChange={(value) => styleChange({ caption_position: value })}
            className="w-full"
          />
        </Field>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <Slider
          label="Font size"
          value={resolved.size}
          min={24}
          max={140}
          step={2}
          onChange={(value) => styleChange({ caption_size: value })}
          valueLabel={`${resolved.size}px`}
        />
        <Slider
          label="Vertical margin"
          value={resolved.marginV}
          min={0}
          max={1000}
          step={10}
          onChange={(value) => styleChange({ caption_margin_v: value })}
          valueLabel={`${resolved.marginV}px`}
          hint="Distance from the bottom edge of the output frame."
        />
      </div>

      <div className="mt-3 grid grid-cols-3 gap-2">
        <ColorField label="Text" value={resolved.textColor} onChange={(value) => styleChange({ text_color: value })} />
        <ColorField label="Highlight" value={resolved.highlightColor} onChange={(value) => styleChange({ highlight_color: value })} />
        <ColorField label="Outline" value={resolved.outlineColor} onChange={(value) => styleChange({ outline_color: value })} />
      </div>

      <div className="mt-3">
        <Slider
          label="Outline width"
          value={resolved.outlineWidth}
          min={0}
          max={14}
          step={0.5}
          onChange={(value) => styleChange({ outline_width: value })}
          valueLabel={resolved.outlineWidth.toFixed(1)}
        />
      </div>

      <div className="mt-3 grid gap-2 sm:grid-cols-2">
        <Toggle
          checked={resolved.uppercase}
          onChange={(checked) => styleChange({ uppercase: checked })}
          label="Uppercase"
          description="Force all caption words to uppercase."
        />
        <Toggle
          checked={settings.word_pop}
          onChange={(checked) => styleChange({ word_pop: checked })}
          label="Word pop"
          description="Scale the active word for extra emphasis."
        />
      </div>
    </Card>
  );
}

function FramingPanel({
  settings,
  onChange,
  projectId,
  frameUrl,
}: {
  settings: RenderSettings;
  onChange: (patch: Partial<RenderSettings>) => void;
  projectId: string;
  frameUrl?: string;
}) {
  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center gap-2">
        <Crop className="h-4 w-4 text-violet-300" />
        <span className="font-display text-sm font-semibold text-white">Reframing & motion</span>
      </div>

      <SegmentedControl
        options={[
          { value: "auto", label: "Auto face" },
          { value: "single", label: "Single" },
          { value: "split", label: "Split" },
          { value: "center", label: "Center" },
        ]}
        value={settings.reframe_mode}
        onChange={(value) => onChange({ reframe_mode: value })}
        className="w-full"
      />
      <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
        {settings.reframe_mode === "auto"
          ? "Tracks faces with MediaPipe, falls back to Haar detection, then center crop. Two speakers trigger a split screen."
          : settings.reframe_mode === "single"
            ? "Always crops one tracked speaker — useful for interviews where the speaker changes."
            : settings.reframe_mode === "split"
              ? "Stacks two detected speakers. If only one face is found, the renderer retries as a single crop."
              : "Fixed center crop. The fastest option and the safest when faces are not detected."}
      </p>

      <div className="mt-3 space-y-2">
        <Toggle
          checked={settings.zoom}
          onChange={(checked) => onChange({ zoom: checked })}
          label="Slow zoom"
          description="Adds a subtle push-in for retention."
        />
        {settings.zoom ? (
          <Slider
            label="Zoom amount"
            value={settings.zoom_amount}
            min={0}
            max={0.2}
            step={0.01}
            onChange={(value) => onChange({ zoom_amount: value })}
            valueLabel={`${(settings.zoom_amount * 100).toFixed(0)}%`}
          />
        ) : null}
      </div>

      <div className="mt-3">
        <Slider
          label="Manual focus X"
          value={settings.manual_focus_x ?? 0.5}
          min={0}
          max={1}
          step={0.01}
          onChange={(value) => onChange({ manual_focus_x: value })}
          valueLabel={`${((settings.manual_focus_x ?? 0.5) * 100).toFixed(0)}%`}
          hint="Optional horizontal anchor (0 = left, 1 = right). Leave at 50% for automatic detection."
        />
        <button
          type="button"
          onClick={() => onChange({ manual_focus_x: null })}
          className="mt-1 text-[10px] text-zinc-500 underline-offset-2 transition hover:text-violet-300 hover:underline"
        >
          Reset to automatic focus
        </button>
      </div>

      <div className="mt-4 border-t border-white/[0.07] pt-3">
        <FacecamEditorControl
          projectId={projectId}
          frameUrl={frameUrl}
          settings={settings}
          aspectRatio={settings.aspect_ratio}
          resolution={settings.output_resolution}
          onChange={onChange}
        />
      </div>
    </Card>
  );
}

function AudioPanel({
  settings,
  onChange,
  music,
  onUpload,
  uploading,
  onDelete,
}: {
  settings: RenderSettings;
  onChange: (patch: Partial<RenderSettings>) => void;
  music: Array<{ name: string; size: number }>;
  onUpload: (file: File) => void;
  uploading: boolean;
  onDelete: (name: string) => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);

  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center gap-2">
        <Volume2 className="h-4 w-4 text-violet-300" />
        <span className="font-display text-sm font-semibold text-white">Audio</span>
      </div>

      <Toggle
        checked={settings.normalize_audio}
        onChange={(checked) => onChange({ normalize_audio: checked })}
        label="Loudness normalization"
        description="EBU R128 two-pass normalization targets -14 LUFS for social platforms."
      />

      <div className="mt-3 space-y-2">
        <Field label="Background music" hint="Upload a track to the local music library, then pick it here.">
          <Select
            value={settings.music_track ?? ""}
            onChange={(event) => onChange({ music_track: event.target.value || null })}
          >
            <option value="">No music</option>
            {music.map((track) => (
              <option key={track.name} value={track.name}>
                {track.name}
              </option>
            ))}
          </Select>
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={inputRef}
            type="file"
            accept="audio/*"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) onUpload(file);
              event.target.value = "";
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<Upload className="h-3.5 w-3.5" />}
            loading={uploading}
            onClick={() => inputRef.current?.click()}
          >
            Upload track
          </Button>
          {settings.music_track ? (
            <>
              <Button size="sm" variant="ghost" icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={() => onChange({ music_track: null })}>
                Clear
              </Button>
              <Button size="sm" variant="danger" onClick={() => onDelete(settings.music_track as string)}>
                Delete file
              </Button>
            </>
          ) : null}
        </div>
      </div>

      <div className="mt-3">
        <Slider
          label="Music volume"
          value={settings.music_volume}
          min={0}
          max={1}
          step={0.01}
          onChange={(value) => onChange({ music_volume: value })}
          valueLabel={`${(settings.music_volume * 100).toFixed(0)}%`}
          hint="Mixed under the normalized voice track with a gentle ducking curve."
        />
      </div>
    </Card>
  );
}

function EditorWorkspace({ clipId }: { clipId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const clipQuery = useClip(clipId);
  const clip = clipQuery.data;
  const project = useProject(clip?.project_id);
  const transcript = useTranscript(clip?.project_id, Boolean(clip));
  const capabilities = useCapabilities();
  const music = useMusic();
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const playheadFrameRef = useRef<number | null>(null);
  const lastPlayheadRef = useRef(0);
  const pendingPlayheadRef = useRef(0);
  const [settings, setSettings] = useState<RenderSettings>(DEFAULT_RENDER);
  const [start, setStart] = useState(0);
  const [end, setEnd] = useState(0);
  const [playhead, setPlayhead] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);

  // Native timeupdate can fire far more often than the caption/playhead UI
  // needs. Coalesce updates to one React commit per frame and at most every 50 ms.
  const commitPlayhead = useCallback((time: number, force = false) => {
    pendingPlayheadRef.current = time;
    if (!force && Math.abs(time - lastPlayheadRef.current) < 0.05) return;
    if (playheadFrameRef.current !== null) return;
    playheadFrameRef.current = requestAnimationFrame(() => {
      playheadFrameRef.current = null;
      const next = pendingPlayheadRef.current;
      lastPlayheadRef.current = next;
      setPlayhead(next);
    });
  }, []);

  useEffect(
    () => () => {
      if (playheadFrameRef.current !== null) cancelAnimationFrame(playheadFrameRef.current);
    },
    [],
  );

  useEffect(() => {
    if (!clip) return;
    setSettings(mergeSettings(clip.render_settings_json));
    setStart(clip.start);
    setEnd(clip.end);
    setPlayhead(0);
    pendingPlayheadRef.current = 0;
    lastPlayheadRef.current = 0;
    setDirty(false);
  }, [clip?.id, clip?.updated_at]); // eslint-disable-line react-hooks/exhaustive-deps

  // Track fullscreen on the preview stage rather than the <video> element: the
  // caption overlay is a sibling of the video, so native video fullscreen would
  // leave every caption behind and letterbox the canvas to the screen ratio.
  useEffect(() => {
    const handleFullscreenChange = () => {
      const element = document.fullscreenElement;
      if (element && element === videoRef.current) {
        void document.exitFullscreen?.();
        return;
      }
      setIsFullscreen(element === stageRef.current);
    };
    document.addEventListener("fullscreenchange", handleFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", handleFullscreenChange);
  }, []);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["clip", clipId] });
    void queryClient.invalidateQueries({ queryKey: ["clips"] });
    void queryClient.invalidateQueries({ queryKey: ["project"] });
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    void queryClient.invalidateQueries({ queryKey: ["exports"] });
  };

  const save = useMutation({
    mutationFn: () =>
      api.updateClip(clipId, {
        render_settings: settings,
        start: Number(start.toFixed(3)),
        end: Number(end.toFixed(3)),
      }),
    onSuccess: () => {
      toast.success("Clip saved", "The new settings will be used on the next render.");
      setDirty(false);
      invalidate();
    },
    onError: (error) => toast.error("Could not save clip", errorMessage(error)),
  });

  const render = useMutation({
    mutationFn: async () => {
      await api.updateClip(clipId, {
        render_settings: settings,
        start: Number(start.toFixed(3)),
        end: Number(end.toFixed(3)),
      });
      return api.renderClip(clipId, settings);
    },
    onSuccess: (result) => {
      toast.success("Render queued", result.message);
      setDirty(false);
      invalidate();
    },
    onError: (error) => toast.error("Could not queue render", errorMessage(error)),
  });

  const uploadMusic = useMutation({
    mutationFn: (file: File) => api.uploadMusic(file),
    onSuccess: (track) => {
      toast.success("Music uploaded", track.name);
      void queryClient.invalidateQueries({ queryKey: ["music"] });
      setSettings((current) => ({ ...current, music_track: track.name }));
      setDirty(true);
    },
    onError: (error) => toast.error("Could not upload music", errorMessage(error)),
  });

  const deleteMusic = useMutation({
    mutationFn: (name: string) => api.deleteMusic(name),
    onSuccess: () => {
      toast.info("Music deleted");
      void queryClient.invalidateQueries({ queryKey: ["music"] });
      setSettings((current) => ({ ...current, music_track: null }));
    },
    onError: (error) => toast.error("Could not delete music", errorMessage(error)),
  });

  const redetectMood = useMutation({
    mutationFn: () => api.detectClipMood(clipId, { force: true }),
    onSuccess: (result) => {
      toast.success("Mood re-detected", result.message);
      setSettings((current) => ({ ...current, mood_mode: "auto", caption_mood: null }));
      invalidate();
    },
    onError: (error) => toast.error("Could not re-detect mood", errorMessage(error)),
  });

  const clipWords = useMemo<TranscriptWord[]>(() => {
    if (!clip || !transcript.data) return [];
    return transcript.data.words
      .filter((word) => word.end > clip.start - 0.05 && word.start < clip.end + 0.05)
      .map((word) => ({
        ...word,
        start: Math.max(0, word.start - clip.start),
        end: Math.max(0, word.end - clip.start),
      }));
  }, [clip, transcript.data]);

  const facecamQuery = useProjectFacecam(
    project.data?.id,
    settings.aspect_ratio,
    settings.output_resolution,
    Boolean(clip && project.data),
  );

  const facecamSelection = useMemo(
    () =>
      resolveFacecamSelection({
        settings,
        project: facecamQuery.data?.selection,
        detectionRegion: facecamQuery.data?.detection?.region,
      }),
    [
      settings.facecam_layout,
      settings.facecam_region,
      settings.facecam_position,
      settings.facecam_scale,
      settings.facecam_custom,
      facecamQuery.data?.selection,
      facecamQuery.data?.detection?.region,
    ],
  );

  const facecamCanvas = useMemo(
    () => canvasForAspect(settings.aspect_ratio, settings.output_resolution),
    [settings.aspect_ratio, settings.output_resolution],
  );

  const facecamPlans = useMemo(
    () =>
      computePlans({
        sourceWidth: project.data?.width ?? facecamQuery.data?.detection.width ?? 1920,
        sourceHeight: project.data?.height ?? facecamQuery.data?.detection.height ?? 1080,
        region: facecamSelection.region,
        canvasWidth: facecamCanvas.width,
        canvasHeight: facecamCanvas.height,
        position:
          facecamSelection.position === "auto"
            ? defaultPosition(facecamSelection.region)
            : facecamSelection.position,
        scale: facecamSelection.scale,
        custom: facecamSelection.custom,
      }),
    [
      project.data?.width,
      project.data?.height,
      facecamQuery.data?.detection.width,
      facecamQuery.data?.detection.height,
      facecamSelection.region,
      facecamSelection.position,
      facecamSelection.scale,
      facecamSelection.custom,
      facecamCanvas.width,
      facecamCanvas.height,
    ],
  );

  const facecamLayout = resolveFacecamCardLayout(facecamSelection.layout, facecamSelection.region);
  const activeFacecamPlan = facecamLayout ? facecamPlans[facecamLayout] : null;
  const rendered = Boolean(clip?.status === "COMPLETED" && clip.video_url);
  const facecamComposed = Boolean(
    !rendered && facecamLayout && activeFacecamPlan?.available && activeFacecamPlan.base_crop,
  );

  if (clipQuery.isLoading || project.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-24 w-full" />
        <div className="grid gap-5 xl:grid-cols-[440px_minmax(0,1fr)]">
          <Skeleton className="h-[560px] w-full" />
          <Skeleton className="h-[560px] w-full" />
        </div>
      </div>
    );
  }

  if (clipQuery.isError || !clip || project.isError || !project.data) {
    return (
      <EmptyState
        icon={<Film className="h-5 w-5" />}
        title="Clip not found"
        description={errorMessage(clipQuery.error ?? project.error)}
        action={
          <Link to="/editor">
            <Button variant="secondary">Choose another clip</Button>
          </Link>
        }
      />
    );
  }

  const previewSrc = fileUrl(rendered ? clip.video_url : clip.preview_url);
  const duration = Math.max(0, end - start);
  const tooShort = duration < 2;
  const aspectDims = ASPECT_DIMS[settings.aspect_ratio];
  const aspectRatio = aspectDims.width / aspectDims.height;
  const fonts = capabilities.data?.fonts ?? ["Arial", "Verdana", "Georgia"];
  const detectedMood = (clip.mood_json?.mood ?? null) as MoodId | null;
  const previewMood: Partial<ClipMood> | null =
    settings.mood_mode === "manual" && settings.caption_mood
      ? { mood: settings.caption_mood }
      : clip.mood_json?.mood
        ? clip.mood_json
        : null;
  const moodActive =
    settings.mood_mode !== "off" &&
    Boolean(settings.mood_mode === "manual" ? settings.caption_mood : detectedMood);

  const patch = (partial: Partial<RenderSettings>) => {
    setSettings((current) => ({ ...current, ...partial }));
    setDirty(true);
  };

  const seekRelative = (seconds: number) => {
    const element = videoRef.current;
    if (!element) return;
    element.currentTime = Math.max(0, Math.min(seconds, duration));
    commitPlayhead(element.currentTime, true);
  };

  const toggleFullscreen = async () => {
    const stage = stageRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
        return;
      }
      await stage.requestFullscreen();
    } catch (error) {
      toast.error("Could not toggle fullscreen", errorMessage(error));
    }
  };

  const saveAndRender = () => {
    if (tooShort) {
      toast.error("Clip too short", "Clips must be at least 2 seconds long.");
      return;
    }
    if (project.data?.duration && end > project.data.duration + 0.25) {
      toast.error("Out of range", "The clip end is past the end of the source video.");
      return;
    }
    render.mutate();
  };

  const busy = save.isPending || render.isPending;

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="Video editor"
        title={clip.title}
        description={`${project.data.title} · ${formatTimecode(start)} → ${formatTimecode(end)} · ${formatDuration(duration)}`}
        actions={
          <>
            <Link to={`/review/${project.data.id}`}>
              <Button variant="ghost" icon={<ArrowLeft className="h-4 w-4" />}>
                Review studio
              </Button>
            </Link>
            <Button
              variant="secondary"
              icon={<Save className="h-4 w-4" />}
              loading={save.isPending}
              disabled={busy || !dirty}
              onClick={() => save.mutate()}
            >
              Save settings
            </Button>
            {rendered ? (
              <Button
                variant="primary"
                icon={<Send className="h-4 w-4" />}
                disabled={busy}
                onClick={() => setPublishOpen(true)}
              >
                Publish
              </Button>
            ) : null}
            <Button
              variant={rendered ? "secondary" : "primary"}
              icon={<Scissors className="h-4 w-4" />}
              loading={render.isPending}
              disabled={busy || clip.status === "RENDERING"}
              onClick={saveAndRender}
            >
              {clip.status === "RENDERING"
                ? "Rendering…"
                : `${rendered ? "Re-render" : "Render"} ${settings.aspect_ratio}`}
            </Button>
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <ClipStatusBadge status={clip.status} />
          <Badge tone="slate">{formatScore(clip.composite_score)} score</Badge>
          {detectedMood && MOOD_META[detectedMood] ? (
            <Badge tone={MOOD_META[detectedMood].tone} dot>
              {MOOD_META[detectedMood].label}
            </Badge>
          ) : null}
          {clip.category ? <Badge tone="slate">{clip.category}</Badge> : null}
          {dirty ? <Badge tone="amber">unsaved changes</Badge> : <Badge tone="emerald">saved</Badge>}
          {rendered && clip.file_size ? <Badge tone="slate">{(clip.file_size / 1024 / 1024).toFixed(1)} MB</Badge> : null}
        </div>
      </PageHeader>

      {clip.status === "RENDERING" ? (
        <Alert tone="amber" title="A render is in progress">
          Progress is shown on the <Link to={`/processing/${project.data.id}`} className="underline">processing page</Link>. Editing is
          disabled until the worker finishes.
        </Alert>
      ) : null}

      {rendered ? (
        <Alert tone="emerald" title="Rendered file available">
          Saving new settings invalidates this MP4 and marks the clip approved again. Re-render to apply changes.
          <a href={fileUrl(clip.video_url)} download className="ml-2 inline-flex items-center gap-1 underline">
            <Download className="h-3 w-3" /> Download current file
          </a>
        </Alert>
      ) : null}

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,440px)_minmax(0,1fr)]">
        <div className="space-y-4">
          <Card className="overflow-hidden">
            <div className="flex items-center justify-between gap-2 border-b border-white/[0.07] px-4 py-3">
              <div className="flex items-center gap-2">
                <Play className="h-4 w-4 text-violet-300" />
                <span className="font-display text-sm font-semibold text-white">
                  {ASPECT_LABELS[settings.aspect_ratio]} preview
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-[10px] text-zinc-600">
                  {rendered ? "rendered MP4" : facecamComposed ? "live facecam preview" : "approximate crop"}
                </span>
                <IconButton label="Maximize preview" onClick={() => void toggleFullscreen()} className="h-7 w-7">
                  <Maximize2 className="h-3.5 w-3.5" />
                </IconButton>
              </div>
            </div>
            <div className="bg-[radial-gradient(circle_at_50%_0%,rgba(139,92,246,0.12),transparent_70%)] p-4">
              <div
                ref={stageRef}
                className={cn(isFullscreen && "relative flex h-full w-full items-center justify-center bg-black")}
              >
                <div
                  className={cn(
                    "relative overflow-hidden bg-black",
                    isFullscreen
                      ? "rounded-xl ring-1 ring-white/10"
                      : "mx-auto w-full rounded-2xl ring-1 ring-white/15 shadow-2xl",
                    !isFullscreen &&
                      (settings.aspect_ratio === "16:9"
                        ? "aspect-video max-w-[440px]"
                        : settings.aspect_ratio === "1:1"
                          ? "aspect-square max-w-[340px]"
                          : "aspect-[9/16] max-w-[300px]"),
                  )}
                  style={
                    isFullscreen
                      ? {
                          width: `min(100vw, calc(100vh * ${aspectRatio}))`,
                          height: `min(100vh, calc(100vw / ${aspectRatio}))`,
                        }
                      : undefined
                  }
                >
                  <ClipPreviewStage
                    key={previewSrc}
                    videoRef={videoRef}
                    mediaId={`editor:${clipId}`}
                    src={previewSrc}
                    poster={clip.thumbnail_url ? fileUrl(clip.thumbnail_url) : undefined}
                    objectFit={rendered ? "contain" : "cover"}
                    composed={facecamComposed}
                    plan={facecamComposed ? activeFacecamPlan : null}
                    canvas={facecamCanvas}
                    currentTime={playhead}
                    onTime={commitPlayhead}
                  >
                    <CaptionOverlay
                      words={clipWords}
                      currentTime={playhead}
                      settings={settings}
                      mood={previewMood}
                      fallbackText={clip.transcript}
                    />
                  </ClipPreviewStage>
                </div>
                {isFullscreen ? (
                  <div className="pointer-events-none absolute inset-x-0 top-0 z-20 flex items-start justify-between gap-3 p-4">
                    <span className="rounded-full border border-white/10 bg-black/60 px-3 py-1.5 text-[11px] font-medium text-white/80 backdrop-blur">
                      {ASPECT_LABELS[settings.aspect_ratio]} · {ASPECT_CANVAS[settings.aspect_ratio]}
                    </span>
                    <button
                      type="button"
                      onClick={() => void toggleFullscreen()}
                      className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-black/60 px-3 py-1.5 text-[11px] font-semibold text-white backdrop-blur transition hover:bg-black/80"
                    >
                      <Minimize2 className="h-3.5 w-3.5" /> Exit fullscreen
                    </button>
                  </div>
                ) : null}
              </div>
              <p className="mt-3 text-center text-[10px] leading-relaxed text-zinc-600">
                {rendered
                  ? "Live caption overlay is approximate; the MP4 already contains burned-in ASS captions."
                  : facecamComposed
                    ? `The facecam is composited live from the same frame as the gameplay. The final render uses the same crops and overlay geometry at ${ASPECT_CANVAS[settings.aspect_ratio]}.`
                    : `Preview uses a center crop. The final render applies face-aware tracking to a ${ASPECT_CANVAS[settings.aspect_ratio]} frame.`}
              </p>
            </div>
            <div className="grid grid-cols-3 gap-px bg-white/[0.06]">
              {[
                { label: "In", value: formatTimecode(start) },
                { label: "Out", value: formatTimecode(end) },
                { label: "Length", value: formatDuration(duration) },
              ].map((item) => (
                <div key={item.label} className="bg-ink-850 px-3 py-2 text-center">
                  <div className="text-[9px] font-semibold uppercase tracking-[0.14em] text-zinc-600">{item.label}</div>
                  <div className="mt-0.5 font-mono text-xs text-zinc-200">{item.value}</div>
                </div>
              ))}
            </div>
          </Card>

          <Card className="p-4">
            <div className="mb-3 flex items-center gap-2">
              <SlidersHorizontal className="h-4 w-4 text-violet-300" />
              <span className="font-display text-sm font-semibold text-white">Trim</span>
              <span className="ml-auto text-[10px] text-zinc-600">playhead {formatTimecode(start + playhead)}</span>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Start (s)">
                <Input
                  type="number"
                  step="0.05"
                  min={0}
                  max={project.data.duration ?? undefined}
                  value={start}
                  onChange={(event) => {
                    setStart(Number(event.target.value));
                    setDirty(true);
                  }}
                />
              </Field>
              <Field label="End (s)">
                <Input
                  type="number"
                  step="0.05"
                  min={0}
                  max={project.data.duration ?? undefined}
                  value={end}
                  onChange={(event) => {
                    setEnd(Number(event.target.value));
                    setDirty(true);
                  }}
                />
              </Field>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setStart(Number((clip.start + playhead).toFixed(3)));
                  setDirty(true);
                }}
              >
                Set in at playhead
              </Button>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setEnd(Number((clip.start + playhead).toFixed(3)));
                  setDirty(true);
                }}
              >
                Set out at playhead
              </Button>
              <Button size="sm" variant="ghost" onClick={() => seekRelative(0)}>
                Rewind
              </Button>
            </div>
            {tooShort ? <p className="mt-2 text-[11px] text-rose-400">Clips must be at least 2 seconds long.</p> : null}
            <p className="mt-2 text-[10px] leading-relaxed text-zinc-600">
              The renderer snaps these boundaries to the nearest transcript word so captions never start mid-word.
            </p>
          </Card>

          <Card className="p-4">
            <div className="mb-2 flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-violet-300" />
              <span className="font-display text-sm font-semibold text-white">Editorial context</span>
            </div>
            <p className="text-xs leading-relaxed text-zinc-400">{clip.hook ?? clip.description ?? "No hook was generated for this clip."}</p>
            {clip.reason ? <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">{clip.reason}</p> : null}
            <div className="mt-2 flex flex-wrap gap-1.5">
              {(clip.warnings_json ?? []).map((warning, index) => (
                <Badge key={index} tone="amber">
                  {warning}
                </Badge>
              ))}
              {clip.category ? <Badge tone="slate">{CLIP_CATEGORIES.includes(clip.category) ? clip.category : clip.category}</Badge> : null}
            </div>
          </Card>
        </div>

        <div className="space-y-4">
          <MoodPanel
            settings={settings}
            mood={clip.mood_json}
            moods={capabilities.data?.moods ?? []}
            animations={capabilities.data?.animations ?? []}
            onChange={patch}
            onRedetect={() => redetectMood.mutate()}
            redetecting={redetectMood.isPending}
          />
          <CaptionPanel settings={settings} fonts={fonts} mood={previewMood} moodActive={moodActive} onChange={patch} />
          <FramingPanel
            settings={settings}
            onChange={patch}
            projectId={project.data.id}
            frameUrl={project.data.thumbnail_url ? fileUrl(project.data.thumbnail_url) : undefined}
          />
          <AudioPanel
            settings={settings}
            onChange={patch}
            music={music.data?.items ?? []}
            onUpload={(file) => uploadMusic.mutate(file)}
            uploading={uploadMusic.isPending}
            onDelete={(name) => deleteMusic.mutate(name)}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.07] bg-ink-850/80 p-3">
            <div className="flex items-center gap-2 text-[11px] text-zinc-500">
              <Settings2 className="h-3.5 w-3.5" />
              Render target: {ASPECT_CANVAS[settings.aspect_ratio]} · H.264 · AAC ·{" "}
              {capabilities.data?.limits.render_fps ?? 30} fps
              {moodActive && MOOD_META[detectedMood ?? ""] ? ` · ${MOOD_META[detectedMood ?? ""].label} captions` : ""}
            </div>
            <div className="flex gap-2">
              <Button
                variant="ghost"
                size="sm"
                icon={<RotateCcw className="h-3.5 w-3.5" />}
                onClick={() => {
                  setSettings(mergeSettings(clip.render_settings_json));
                  setStart(clip.start);
                  setEnd(clip.end);
                  setDirty(false);
                }}
              >
                Reset
              </Button>
              <Button
                variant="secondary"
                size="sm"
                icon={<Save className="h-3.5 w-3.5" />}
                loading={save.isPending}
                disabled={busy || !dirty}
                onClick={() => save.mutate()}
              >
                Save
              </Button>
              <Button
                variant="primary"
                size="sm"
                icon={<Scissors className="h-3.5 w-3.5" />}
                loading={render.isPending}
                disabled={busy || clip.status === "RENDERING"}
                onClick={saveAndRender}
              >
                Render
              </Button>
            </div>
          </div>
        </div>
      </div>

      {rendered || clip.metadata_status !== "NONE" ? <UploadMetadataPanel clip={clip} /> : null}

      <PublishDialog
        open={publishOpen}
        clipId={clip.id}
        onClose={() => setPublishOpen(false)}
        onQueued={() => {
          void queryClient.invalidateQueries({ queryKey: ["publish-jobs"] });
        }}
      />
    </div>
  );
}

function EditorPicker() {
  const projects = useProjects({ limit: 100 });
  const [projectId, setProjectId] = useState<string | null>(null);
  const available = (projects.data?.items ?? []).filter((project) => project.clip_count > 0);
  const effectiveProjectId = projectId ?? available[0]?.id ?? null;
  const clips = useProjectClips(effectiveProjectId ?? undefined);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Video editor"
        title="Style and export a clip"
        description="Pick any suggested or rendered clip to tune mood-aware captions, reframing, music and trim, then render a fresh MP4 in 9:16, 16:9 or 1:1."
        actions={
          <Link to="/new">
            <Button variant="primary" icon={<Sparkles className="h-4 w-4" />}>
              New project
            </Button>
          </Link>
        }
      />

      {projects.isLoading ? (
        <Skeleton className="h-12 w-80" />
      ) : available.length === 0 ? (
        <EmptyState
          icon={<Scissors className="h-5 w-5" />}
          title="No clips to edit"
          description="Analyze a project first. Suggested clips become editable immediately; rendered clips get a live preview."
          action={
            <Link to="/new">
              <Button variant="primary">Start a project</Button>
            </Link>
          }
        />
      ) : (
        <>
          <Card className="flex flex-wrap items-center gap-3 p-3">
            <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Project</span>
            <Select
              value={effectiveProjectId ?? ""}
              onChange={(event) => setProjectId(event.target.value)}
              className="h-9 w-full py-1.5 text-xs sm:w-80"
            >
              {available.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.title} · {project.clip_count} clips
                </option>
              ))}
            </Select>
            {effectiveProjectId ? (
              <Link to={`/review/${effectiveProjectId}`} className="ml-auto">
                <Button size="sm" variant="ghost" icon={<ArrowLeft className="h-3.5 w-3.5" />}>
                  Review studio
                </Button>
              </Link>
            ) : null}
          </Card>

          {clips.isLoading ? (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              <Skeleton className="h-64 w-full" />
              <Skeleton className="h-64 w-full" />
              <Skeleton className="h-64 w-full" />
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {(clips.data?.items ?? []).map((clip) => (
                <Link key={clip.id} to={`/editor/${clip.id}`}>
                  <Card hover className="group h-full overflow-hidden">
                    <div className="relative aspect-[16/10] bg-ink-900">
                      {clip.thumbnail_url ? (
                        <img
                          src={fileUrl(clip.thumbnail_url)}
                          alt=""
                          className="h-full w-full object-cover opacity-80 transition group-hover:opacity-100"
                          loading="lazy"
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center">
                          <Film className="h-6 w-6 text-zinc-700" />
                        </div>
                      )}
                      <div className="absolute left-2 top-2">
                        <ClipStatusBadge status={clip.status} />
                      </div>
                      <div className="absolute bottom-2 right-2 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10px] text-white/90">
                        {formatDuration(clip.duration)}
                      </div>
                    </div>
                    <div className="p-3.5">
                      <div className="flex items-start justify-between gap-2">
                        <h3 className="line-clamp-2 text-[13px] font-semibold text-zinc-200 group-hover:text-white">{clip.title}</h3>
                        <Badge tone="slate">{formatScore(clip.composite_score)}</Badge>
                      </div>
                      <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-zinc-500">{clip.hook ?? clip.transcript}</p>
                      <div className="mt-2 flex items-center gap-1.5 text-[10px] text-zinc-600">
                        <Palette className="h-3 w-3" />
                        {CAPTION_PRESET_NAMES[clip.render_settings_json.caption_preset ?? "modern_podcast"]}
                        <Music className="ml-2 h-3 w-3" />
                        {clip.render_settings_json.music_track ? "music on" : "no music"}
                      </div>
                    </div>
                  </Card>
                </Link>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function EditorPage() {
  const { clipId } = useParams<{ clipId: string }>();
  if (!clipId) return <EditorPicker />;
  return <EditorWorkspace clipId={clipId} />;
}
