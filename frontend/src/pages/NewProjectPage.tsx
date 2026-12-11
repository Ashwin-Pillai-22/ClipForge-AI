import { useEffect, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  CheckCircle2,
  FileVideo,
  Gauge,
  Link2,
  ListChecks,
  Lock,
  Sparkles,
  UploadCloud,
  Wand2,
  X,
} from "lucide-react";
import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatBytes, formatDuration } from "../lib/format";
import { applyEditingPreset, defaultAutoProcessConfig } from "../lib/autoProcess";
import {
  SENSITIVITY_LEVELS,
  SENSITIVITY_LEVEL_HINTS,
  SENSITIVITY_LEVEL_LABELS,
} from "../lib/live";
import { useAutoEditSettings, useCapabilities } from "../lib/queries";
import type { AnalysisSettings, AutoProcessConfig } from "../lib/types";
import { useToast } from "../components/Toasts";
import { AutoProcessConfigPanel } from "../components/AutoProcessConfigPanel";
import {
  Alert,
  Badge,
  Button,
  Card,
  Field,
  Input,
  PageHeader,
  ProgressBar,
  SegmentedControl,
  Select,
  Slider,
  Tabs,
  Textarea,
  Toggle,
} from "../components/ui";

const DEFAULT_EXTENSIONS = [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpg", ".mpeg", ".ts"];
const LANGUAGES = [
  ["", "Auto-detect"],
  ["en", "English"],
  ["es", "Spanish"],
  ["fr", "French"],
  ["de", "German"],
  ["pt", "Portuguese"],
  ["it", "Italian"],
  ["hi", "Hindi"],
  ["ja", "Japanese"],
  ["ko", "Korean"],
  ["zh", "Chinese"],
  ["ar", "Arabic"],
  ["ru", "Russian"],
] as const;

type SourceMode = "upload" | "url";
type Phase = "idle" | "creating" | "uploading" | "ingesting" | "analyzing";

export function NewProjectPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const capabilities = useCapabilities();
  const autoEditSettings = useAutoEditSettings();

  const [mode, setMode] = useState<SourceMode>("upload");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState("");
  const [dragging, setDragging] = useState(false);
  const [minSec, setMinSec] = useState(20);
  const [maxSec, setMaxSec] = useState(60);
  const [maxClips, setMaxClips] = useState(8);
  const [style, setStyle] = useState<AnalysisSettings["style"]>("auto");
  const [language, setLanguage] = useState("");
  const [prompt, setPrompt] = useState("");
  const [sceneDetection, setSceneDetection] = useState(true);
  const [sensitivityLevel, setSensitivityLevel] = useState<AnalysisSettings["sensitivity_level"]>("balanced");
  const [autoProcess, setAutoProcess] = useState(false);
  const [autoConfig, setAutoConfig] = useState<AutoProcessConfig>(() => defaultAutoProcessConfig());
  const seededAutoConfig = useRef(false);

  useEffect(() => {
    if (seededAutoConfig.current || !autoEditSettings.data) return;
    seededAutoConfig.current = true;
    setAutoConfig(
      applyEditingPreset(autoEditSettings.data.config, autoEditSettings.data.preset),
    );
    setAutoProcess(autoEditSettings.data.auto_edit_enabled);
  }, [autoEditSettings.data]);

  const [phase, setPhase] = useState<Phase>("idle");
  const [uploadPercent, setUploadPercent] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [sourceReady, setSourceReady] = useState(false);
  const projectIdRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const allowedExtensions = capabilities.data?.limits.allowed_extensions ?? DEFAULT_EXTENSIONS;
  const maxUploadMb = capabilities.data?.limits.max_upload_mb ?? 4096;

  const busy = phase !== "idle";

  function validateFile(candidate: File): string | null {
    const extension = `.${candidate.name.split(".").pop()?.toLowerCase() ?? ""}`;
    if (!allowedExtensions.includes(extension)) {
      return `Unsupported file type ${extension}. Allowed: ${allowedExtensions.join(", ")}`;
    }
    if (candidate.size > maxUploadMb * 1024 * 1024) {
      return `This file is ${formatBytes(candidate.size)}. The limit is ${maxUploadMb} MB.`;
    }
    if (candidate.size === 0) return "The selected file is empty.";
    return null;
  }

  function pickFile(candidate: File | undefined) {
    if (!candidate) return;
    const problem = validateFile(candidate);
    if (problem) {
      setError(problem);
      setFile(null);
      return;
    }
    setError(null);
    setFile(candidate);
    if (!title.trim()) {
      setTitle(candidate.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").slice(0, 120));
    }
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (busy) return;
    pickFile(event.dataTransfer.files?.[0]);
  }

  const launch = useMutation({
    mutationFn: async () => {
      if (!title.trim()) throw new Error("Give the project a title first.");
      if (mode === "upload" && !file) throw new Error("Choose a video file to upload.");
      if (mode === "url" && !url.trim()) throw new Error("Paste an authorized video URL.");
      if (maxSec < minSec) throw new Error("Maximum clip length must be at least the minimum.");

      const settings: AnalysisSettings = {
        target_min_sec: minSec,
        target_max_sec: maxSec,
        max_clips: maxClips,
        language: language || null,
        style,
        prompt: prompt.trim() || null,
        use_scene_detection: sceneDetection,
        sensitivity_level: sensitivityLevel,
      };

      let projectId = projectIdRef.current;
      if (!projectId) {
        setPhase("creating");
        const created = await api.createProject({
          title: title.trim(),
          source_type: mode,
          source_url: mode === "url" ? url.trim() : null,
          settings,
        });
        projectId = created.id;
        projectIdRef.current = created.id;
      }

      if (!sourceReady) {
        if (mode === "upload" && file) {
          setPhase("uploading");
          setUploadPercent(0);
          abortRef.current = new AbortController();
          await api.uploadSource(projectId, file, setUploadPercent, abortRef.current.signal);
        } else if (mode === "url") {
          setPhase("ingesting");
          await api.ingestUrl(projectId, url.trim());
        }
        setSourceReady(true);
      }

      setPhase("analyzing");
      if (autoProcess) {
        const run = await api.createAutoProcessRun(projectId, autoConfig);
        return { projectId, runId: run.id };
      }
      await api.analyzeProject(projectId);
      return { projectId, runId: null };
    },
    onSuccess: ({ projectId, runId }) => {
      if (runId) {
        toast.success("Auto process started", "Clips will be captioned, rendered and prepared for review automatically.");
        void queryClient.invalidateQueries({ queryKey: ["auto-process-runs"] });
        void queryClient.invalidateQueries({ queryKey: ["projects"] });
        void queryClient.invalidateQueries({ queryKey: ["stats"] });
        navigate(`/auto-process/${runId}`);
        return;
      }
      toast.success("Analysis queued", "The local worker will transcribe, detect and rank clips.");
      void queryClient.invalidateQueries({ queryKey: ["projects"] });
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      navigate(`/processing/${projectId}`);
    },
    onError: (mutationError) => {
      setPhase("idle");
      setUploadPercent(0);
      const message = errorMessage(mutationError);
      setError(message);
      toast.error("Could not start the project", message);
    },
  });

  const estimatedClips = Math.max(1, Math.min(maxClips, Math.round((maxClips * 60) / Math.max(maxSec, 1))));
  const selectedSourceLabel = mode === "upload" ? file?.name : url;

  return (
    <div>
      <PageHeader
        eyebrow="New project"
        title="Bring in a video, leave with vertical clips"
        description="Everything runs on this machine. The first analysis downloads the Whisper weights once; after that the pipeline is fully offline."
        actions={
          <Link to="/">
            <Button variant="ghost">Back to dashboard</Button>
          </Link>
        }
      />

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-5">
          <Card className="p-5">
            <div className="mb-4 flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-violet-500/15 text-[11px] font-semibold text-violet-300">1</span>
              <h2 className="font-display text-sm font-semibold text-white">Project & source</h2>
            </div>

            <Field label="Project title" htmlFor="project-title" hint="Used for the dashboard, exports and ZIP filenames.">
              <Input
                id="project-title"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="e.g. Founder interview — growth lessons"
                maxLength={300}
                disabled={busy}
              />
            </Field>

            <div className="mt-5">
              <Tabs
                value={mode}
                onChange={(value) => {
                  setMode(value);
                  setError(null);
                }}
                tabs={[
                  { value: "upload", label: "Upload file" },
                  { value: "url", label: "Paste URL" },
                ]}
                className="w-fit"
              />
            </div>

            {mode === "upload" ? (
              <div
                onDragOver={(event) => {
                  event.preventDefault();
                  if (!busy) setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={onDrop}
                className={cn(
                  "mt-4 rounded-2xl border border-dashed p-6 text-center transition",
                  dragging ? "border-violet-400/70 bg-violet-500/[0.08]" : "border-white/15 bg-white/[0.015]",
                  busy && "opacity-60",
                )}
              >
                {file ? (
                  <div className="flex flex-col items-center gap-3">
                    <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-violet-500/25 bg-violet-500/10 text-violet-300">
                      <FileVideo className="h-5 w-5" />
                    </div>
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium text-white">{file.name}</div>
                      <div className="mt-0.5 text-xs text-zinc-500">
                        {formatBytes(file.size)} · {file.type || "video"}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <label className="cursor-pointer rounded-lg border border-white/10 bg-ink-800 px-3 py-1.5 text-xs text-zinc-300 transition hover:border-white/20 hover:text-white">
                        Replace file
                        <input
                          type="file"
                          className="sr-only"
                          accept={allowedExtensions.join(",")}
                          disabled={busy}
                          onChange={(event) => pickFile(event.target.files?.[0])}
                        />
                      </label>
                      <Button size="sm" variant="ghost" icon={<X className="h-3 w-3" />} onClick={() => setFile(null)} disabled={busy}>
                        Remove
                      </Button>
                    </div>
                  </div>
                ) : (
                  <label className="flex cursor-pointer flex-col items-center gap-3">
                    <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-violet-500/25 bg-violet-500/[0.08] text-violet-300">
                      <UploadCloud className="h-5 w-5" />
                    </div>
                    <div>
                      <div className="text-sm font-medium text-white">Drop a video here, or browse</div>
                      <div className="mt-1 text-xs text-zinc-500">
                        {allowedExtensions.join(" ")} · up to {maxUploadMb} MB
                      </div>
                    </div>
                    <span className="rounded-lg border border-violet-400/30 bg-violet-600/90 px-3.5 py-2 text-xs font-semibold text-white">
                      Choose video
                    </span>
                    <input
                      type="file"
                      className="sr-only"
                      accept={allowedExtensions.join(",")}
                      disabled={busy}
                      onChange={(event) => pickFile(event.target.files?.[0])}
                    />
                  </label>
                )}
              </div>
            ) : (
              <div className="mt-4 space-y-3">
                <Field
                  label="Video URL"
                  htmlFor="source-url"
                  hint="Only download content you own or have permission to use. yt-dlp is used locally with an SSRF guard."
                >
                  <div className="relative">
                    <Link2 className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-500" />
                    <Input
                      id="source-url"
                      value={url}
                      onChange={(event) => setUrl(event.target.value)}
                      placeholder="https://www.youtube.com/watch?v=…"
                      className="pl-9"
                      disabled={busy}
                    />
                  </div>
                </Field>
                <Alert tone="amber" title="Authorized content only">
                  ClipForge does not bypass DRM or access controls. Use your own uploads or content you have
                  permission to process.
                </Alert>
              </div>
            )}

            {uploadPercent > 0 && phase === "uploading" ? (
              <div className="mt-4">
                <div className="mb-1 flex justify-between text-[11px]">
                  <span className="text-violet-300">Uploading to local storage</span>
                  <span className="font-mono text-zinc-400">{uploadPercent.toFixed(0)}%</span>
                </div>
                <ProgressBar value={uploadPercent} />
              </div>
            ) : null}
          </Card>

          <Card className="p-5">
            <div className="mb-4 flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-violet-500/15 text-[11px] font-semibold text-violet-300">2</span>
              <h2 className="font-display text-sm font-semibold text-white">Editorial direction</h2>
              <Badge tone="violet" className="ml-auto">
                AI guidance
              </Badge>
            </div>

            <div className="grid gap-5 sm:grid-cols-2">
              <Slider
                label="Shortest clip"
                value={minSec}
                min={8}
                max={120}
                step={1}
                valueLabel={`${minSec}s`}
                onChange={(value) => {
                  setMinSec(value);
                  if (value > maxSec) setMaxSec(value);
                }}
                hint="Clips shorter than this are rejected."
              />
              <Slider
                label="Longest clip"
                value={maxSec}
                min={10}
                max={180}
                step={1}
                valueLabel={`${maxSec}s`}
                onChange={(value) => {
                  setMaxSec(value);
                  if (value < minSec) setMinSec(value);
                }}
                hint="The detector will trim or extend to fit."
              />
              <Slider
                label="Maximum suggestions"
                value={maxClips}
                min={1}
                max={20}
                step={1}
                valueLabel={`${maxClips}`}
                onChange={setMaxClips}
                hint="The ranker keeps the strongest, de-duplicated moments."
              />
              <Field label="Content style" htmlFor="style" hint="Biases the LLM toward the right kind of moment.">
                <Select id="style" value={style} onChange={(event) => setStyle(event.target.value as AnalysisSettings["style"])}>
                  <option value="auto">Auto-detect</option>
                  <option value="podcast">Podcast</option>
                  <option value="interview">Interview</option>
                  <option value="educational">Educational</option>
                  <option value="entertainment">Entertainment</option>
                </Select>
              </Field>
              <Field label="Spoken language" htmlFor="language" hint="Leave on auto-detect unless the audio is mixed.">
                <Select id="language" value={language} onChange={(event) => setLanguage(event.target.value)}>
                  {LANGUAGES.map(([value, label]) => (
                    <option key={value || "auto"} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </Field>
              <div className="sm:col-span-2">
                <Field
                  label="Custom instruction (optional)"
                  htmlFor="prompt"
                  hint="Steer the detector: topics to favor, inside jokes to avoid, the audience, the platform."
                >
                  <Textarea
                    id="prompt"
                    value={prompt}
                    onChange={(event) => setPrompt(event.target.value.slice(0, 600))}
                    placeholder="Prioritize contrarian takes and concrete numbers. Avoid introductions and sponsor reads."
                    maxLength={600}
                  />
                  <div className="mt-1 text-right font-mono text-[10px] text-zinc-600">{prompt.length}/600</div>
                </Field>
              </div>
            </div>

            <div className="mt-4">
              <Field
                label="Detection sensitivity"
                hint={SENSITIVITY_LEVEL_HINTS[sensitivityLevel ?? "balanced"]}
              >
                <SegmentedControl
                  className="w-fit"
                  value={sensitivityLevel ?? "balanced"}
                  options={SENSITIVITY_LEVELS.map((level) => ({
                    value: level,
                    label: SENSITIVITY_LEVEL_LABELS[level],
                  }))}
                  onChange={(level) => setSensitivityLevel(level)}
                />
              </Field>
            </div>

            <div className="mt-4">
              <Toggle
                checked={sceneDetection}
                onChange={setSceneDetection}
                label="Scene-aware boundaries"
                description="Uses PySceneDetect to avoid cutting mid-shot when trimming clip edges."
              />
            </div>
          </Card>

          <Card className="p-5">
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-violet-500/15 text-[11px] font-semibold text-violet-300">3</span>
              <h2 className="font-display text-sm font-semibold text-white">Auto process &amp; publish</h2>
              <Badge tone="violet" className="ml-auto">
                Optional
              </Badge>
            </div>

            <Toggle
              checked={autoProcess}
              onChange={setAutoProcess}
              label="Run the full pipeline automatically"
              description="Captions, rendering, per-clip SEO metadata, validation and optional publishing. Leave it off to keep the current review-first workflow."
              disabled={busy}
            />

            {autoProcess ? (
              <div className="mt-3 flex items-start gap-2 rounded-xl border border-violet-500/20 bg-violet-500/[0.05] p-3 text-[11px] leading-relaxed text-violet-200/80">
                <ListChecks className="mt-0.5 h-3.5 w-3.5 shrink-0 text-violet-300" />
                Each clip is processed independently, so one failure never stops the rest. Publishing defaults to
                save-only with manual approval.
              </div>
            ) : null}
          </Card>

          {autoProcess ? (
            <AutoProcessConfigPanel value={autoConfig} onChange={setAutoConfig} disabled={busy} />
          ) : null}

          {error ? (
            <Alert tone="rose" title="Could not continue">
              {error}
            </Alert>
          ) : null}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="text-[11px] text-zinc-500">
              {projectIdRef.current ? (
                <span className="inline-flex items-center gap-1.5">
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                  Draft project created · {projectIdRef.current}
                </span>
              ) : (
                "A draft is created only when you start the pipeline."
              )}
            </div>
            <div className="flex gap-2">
              {busy ? (
                <Button
                  variant="danger"
                  onClick={() => {
                    abortRef.current?.abort();
                    setPhase("idle");
                    setUploadPercent(0);
                  }}
                >
                  Stop upload
                </Button>
              ) : null}
              <Button
                variant="primary"
                size="lg"
                loading={busy}
                onClick={() => launch.mutate()}
                icon={!busy ? <Sparkles className="h-4 w-4" /> : undefined}
                disabled={busy || (mode === "upload" ? !file : !url.trim()) || !title.trim()}
              >
                {phase === "creating"
                  ? "Creating project…"
                  : phase === "uploading"
                    ? `Uploading ${uploadPercent.toFixed(0)}%`
                    : phase === "ingesting"
                      ? "Downloading source…"
                      : phase === "analyzing"
                        ? autoProcess
                          ? "Starting auto process…"
                          : "Queueing analysis…"
                        : sourceReady
                          ? autoProcess
                            ? "Start auto process"
                            : "Start analysis"
                          : autoProcess
                            ? "Create & auto process"
                            : "Create & analyze"}
                {!busy ? <ArrowRight className="h-4 w-4" /> : null}
              </Button>
            </div>
          </div>
        </div>

        <aside className="space-y-4 xl:sticky xl:top-24 xl:self-start">
          <Card className="overflow-hidden">
            <div className="border-b border-white/[0.06] bg-gradient-to-br from-violet-600/15 via-transparent to-ember-500/5 p-4">
              <div className="flex items-center gap-2 text-xs font-semibold text-white">
                <Wand2 className="h-3.5 w-3.5 text-violet-300" /> What happens next
              </div>
            </div>
            <div className="space-y-4 p-4">
              {[
                {
                  title: "Probe & extract",
                  body: "FFprobe validates the file; audio is extracted to 16 kHz WAV.",
                  icon: Gauge,
                },
                {
                  title: "Word-level transcript",
                  body: "faster-whisper produces timestamps for every word, enabling precise captions.",
                  icon: Sparkles,
                },
                {
                  title: "Highlight detection",
                  body: "Your local LLM uses transcript and audio/visual signals to score hooks, emotion, value and story.",
                  icon: Wand2,
                },
                {
                  title: "Review & render",
                  body: "Approve the best clips, tune captions, then render 1080×1920 H.264/AAC.",
                  icon: FileVideo,
                },
              ].map((step, index) => (
                <div key={step.title} className="flex gap-3">
                  <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-white/10 bg-white/[0.03] text-violet-300">
                    <step.icon className="h-3.5 w-3.5" />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-zinc-200">
                      {index + 1}. {step.title}
                    </div>
                    <p className="mt-0.5 text-[11px] leading-relaxed text-zinc-500">{step.body}</p>
                  </div>
                </div>
              ))}
            </div>
          </Card>

          <Card className="p-4">
            <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Project estimate</div>
            <dl className="mt-3 space-y-2 text-xs">
              <div className="flex justify-between gap-3">
                <dt className="text-zinc-500">Source</dt>
                <dd className="max-w-[190px] truncate text-right text-zinc-300">{selectedSourceLabel || "Not selected"}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-zinc-500">Clip window</dt>
                <dd className="font-mono text-zinc-300">
                  {formatDuration(minSec)} – {formatDuration(maxSec)}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-zinc-500">Suggestions</dt>
                <dd className="text-zinc-300">up to {maxClips}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-zinc-500">Detection</dt>
                <dd className="text-zinc-300">{SENSITIVITY_LEVEL_LABELS[sensitivityLevel ?? "balanced"]}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-zinc-500">Output</dt>
                <dd className="text-zinc-300">1080×1920 · 30 fps</dd>
              </div>
            </dl>
            <div className="mt-3 rounded-lg border border-violet-500/15 bg-violet-500/[0.05] p-2.5 text-[10px] leading-relaxed text-violet-200/80">
              Roughly {estimatedClips} high-signal moment{estimatedClips === 1 ? "" : "s"} can fit in a typical
              hour-long recording. Actual results depend on the content.
            </div>
          </Card>

          <div className="flex items-start gap-2 rounded-xl border border-white/[0.06] bg-white/[0.015] p-3 text-[10px] leading-relaxed text-zinc-500">
            <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
            Media, transcripts and renders stay under <span className="font-mono text-zinc-400">backend/storage</span>.
            The only network calls are the one-time model download and optional URL ingest.
          </div>
        </aside>
      </div>
    </div>
  );
}
