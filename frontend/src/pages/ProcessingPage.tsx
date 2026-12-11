import { useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  Check,
  Clock,
  Film,
  FileText,
  ListChecks,
  RotateCcw,
  Scissors,
  Sparkles,
  Square,
  Volume2,
  Wand2,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { usePlaybackReporter } from "../lib/mediaPlayback";
import { cn, formatDate, formatDuration, formatTimecode, truncate } from "../lib/format";
import { useJobs, useProject, useProjects, useTranscript } from "../lib/queries";
import { ANALYSIS_STAGES, isJobActive } from "../lib/status";
import type { Job, Project, TranscriptSegment } from "../lib/types";
import { JobActions } from "../components/JobActions";
import { JobCard } from "../components/JobCard";
import { FacecamProjectPanel } from "../components/FacecamLayoutSelector";
import { ProjectStatusBadge } from "../components/StatusBadges";
import { useToast } from "../components/Toasts";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  ProgressBar,
  SectionHeader,
  Skeleton,
  Tabs,
} from "../components/ui";

type TranscriptTab = "transcript" | "segments";

function AnalysisTrack({ job }: { job: Job | null }) {
  if (!job) return null;
  const failed = job.status === "FAILED" || job.status === "CANCELLED";
  const effectiveStatus =
    job.status === "PAUSED"
      ? String((job.payload_json?._pause_state as { stage?: string } | undefined)?.stage || job.stage)
      : job.status;
  const currentIndex = ["QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "COMPLETED"].indexOf(effectiveStatus);

  return (
    <div className="grid gap-2 sm:grid-cols-4">
      {ANALYSIS_STAGES.map((stage, index) => {
        const stageIndex = index + 1;
        const state =
          job.status === "COMPLETED" || currentIndex > stageIndex
            ? "done"
            : currentIndex === stageIndex
              ? failed
                ? "failed"
                : "active"
              : "pending";
        return (
          <div
            key={stage.status}
            className={cn(
              "relative rounded-xl border px-3 py-2.5",
              state === "done" && "border-emerald-500/20 bg-emerald-500/[0.05]",
              state === "active" && "border-violet-500/30 bg-violet-500/[0.08]",
              state === "failed" && "border-rose-500/30 bg-rose-500/[0.06]",
              state === "pending" && "border-white/[0.06] bg-white/[0.015]",
            )}
          >
            <div className="flex items-center gap-1.5 text-[11px] font-semibold">
              {state === "done" ? <Check className="h-3 w-3 text-emerald-400" /> : null}
              {state === "active" ? <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-violet-400" /> : null}
              {state === "failed" ? <span className="h-1.5 w-1.5 rounded-full bg-rose-400" /> : null}
              {state === "pending" ? <span className="h-1.5 w-1.5 rounded-full bg-zinc-700" /> : null}
              <span
                className={cn(
                  state === "done" && "text-emerald-300",
                  state === "active" && "text-violet-200",
                  state === "failed" && "text-rose-300",
                  state === "pending" && "text-zinc-600",
                )}
              >
                {stage.label}
              </span>
            </div>
            <div className="mt-0.5 truncate text-[9px] text-zinc-600">{stage.detail}</div>
          </div>
        );
      })}
    </div>
  );
}

function TranscriptViewer({
  segments,
  duration,
  onSeek,
}: {
  segments: TranscriptSegment[];
  duration: number | null;
  onSeek: (seconds: number) => void;
}) {
  const [tab, setTab] = useState<TranscriptTab>("transcript");
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    if (!query.trim()) return segments;
    const needle = query.trim().toLowerCase();
    return segments.filter((segment) => segment.text.toLowerCase().includes(needle));
  }, [segments, query]);

  if (!segments.length) return null;

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] px-4 py-3">
        <div className="flex items-center gap-2">
          <FileText className="h-4 w-4 text-violet-300" />
          <span className="font-display text-sm font-semibold text-white">Word-level transcript</span>
          <Badge tone="slate">{segments.length} segments</Badge>
          {duration ? <Badge tone="slate">{formatDuration(duration)}</Badge> : null}
        </div>
        <div className="flex items-center gap-2">
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search transcript…"
            className="h-8 w-40 rounded-lg border border-white/10 bg-ink-900/80 px-2.5 text-xs text-white placeholder:text-zinc-600 focus:border-violet-500/60 focus:outline-none focus:ring-2 focus:ring-violet-500/20 sm:w-52"
          />
          <Tabs
            tabs={[
              { value: "transcript", label: "Read" },
              { value: "segments", label: "Words" },
            ]}
            value={tab}
            onChange={setTab}
          />
        </div>
      </div>

      <div className="max-h-[460px] overflow-y-auto p-2">
        {tab === "transcript" ? (
          <div className="space-y-0.5">
            {filtered.map((segment) => (
              <button
                key={segment.id}
                type="button"
                onClick={() => onSeek(segment.start)}
                className="group flex w-full items-start gap-3 rounded-lg px-2.5 py-2 text-left transition hover:bg-white/[0.04]"
              >
                <span className="mt-0.5 shrink-0 rounded bg-white/[0.05] px-1.5 py-0.5 font-mono text-[10px] text-zinc-500 group-hover:text-violet-300">
                  {formatTimecode(segment.start)}
                </span>
                <span className="min-w-0 flex-1 text-[13px] leading-relaxed text-zinc-300 group-hover:text-white">
                  {segment.text}
                </span>
                <span className="mt-0.5 hidden shrink-0 items-center gap-1 text-[10px] text-zinc-600 group-hover:flex">
                  <Volume2 className="h-3 w-3" /> seek
                </span>
              </button>
            ))}
            {filtered.length === 0 ? <p className="px-3 py-8 text-center text-xs text-zinc-500">No segments match “{query}”.</p> : null}
          </div>
        ) : (
          <div className="space-y-3 p-2">
            {filtered.map((segment) => (
              <div key={segment.id} className="rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
                <button
                  type="button"
                  onClick={() => onSeek(segment.start)}
                  className="mb-2 font-mono text-[10px] text-zinc-500 transition hover:text-violet-300"
                >
                  {formatTimecode(segment.start)} → {formatTimecode(segment.end)}
                </button>
                <div className="flex flex-wrap gap-x-1.5 gap-y-1">
                  {segment.words.length ? (
                    segment.words.map((word, index) => (
                      <button
                        key={`${segment.id}-${index}-${word.start}`}
                        type="button"
                        onClick={() => onSeek(word.start)}
                        className="rounded px-1 py-0.5 text-[12px] text-zinc-400 transition hover:bg-violet-500/15 hover:text-white"
                        title={`${word.start.toFixed(2)}s → ${word.end.toFixed(2)}s${
                          word.probability != null ? ` · confidence ${(word.probability * 100).toFixed(0)}%` : ""
                        }`}
                      >
                        {word.word}
                      </button>
                    ))
                  ) : (
                    <span className="text-[12px] text-zinc-400">{segment.text}</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </Card>
  );
}

function JobList({
  jobs,
  projectTitles,
  emptyTitle,
  emptyDescription,
}: {
  jobs: Job[];
  projectTitles: Map<string, string>;
  emptyTitle: string;
  emptyDescription: string;
}) {
  if (!jobs.length) {
    return <EmptyState icon={<Activity className="h-5 w-5" />} title={emptyTitle} description={emptyDescription} />;
  }
  return (
    <div className="space-y-3">
      {jobs.map((job) => (
        <JobCard key={job.id} job={job} projectTitle={projectTitles.get(job.project_id)} />
      ))}
    </div>
  );
}

function ProjectProcessingView({ project }: { project: Project }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const playback = usePlaybackReporter(`source:${project.id}`);
  const jobs = useJobs({ project_id: project.id, limit: 12 });
  const transcript = useTranscript(project.id, project.clip_count > 0 || project.status === "READY" || project.status === "COMPLETED");

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["project", project.id] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
    void queryClient.invalidateQueries({ queryKey: ["stats"] });
  };

  const analyze = useMutation({
    mutationFn: () => api.analyzeProject(project.id),
    onSuccess: () => {
      toast.success("Analysis queued", "Probing, transcribing and detecting clips locally.");
      invalidate();
    },
    onError: (error) => toast.error("Could not start analysis", errorMessage(error)),
  });

  const items = jobs.data?.items ?? [];
  const latest = items[0] ?? null;
  const active = latest ? isJobActive(latest.status) : false;
  const sourceUrl = `/api/projects/${project.id}/source`;
  const ready = project.clip_count > 0;

  const seek = (seconds: number) => {
    const element = videoRef.current;
    if (!element) return;
    element.currentTime = seconds;
    void element.play().catch(() => undefined);
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Processing"
        title={project.title}
        description="Every percentage below comes from the worker's real state. The pipeline runs one job at a time to keep RAM and VRAM predictable."
        actions={
          <>
            {ready ? (
              <Link to={`/review/${project.id}`}>
                <Button variant="primary" icon={<Scissors className="h-4 w-4" />}>
                  Review {project.clip_count} clip{project.clip_count === 1 ? "" : "s"}
                </Button>
              </Link>
            ) : null}
            {!active && project.status !== "DRAFT" ? (
              <Button
                variant="outline"
                icon={<Wand2 className="h-4 w-4" />}
                loading={analyze.isPending}
                onClick={() => analyze.mutate()}
              >
                Re-run analysis
              </Button>
            ) : null}
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <ProjectStatusBadge status={project.status} />
          {project.duration ? <Badge tone="slate">{formatDuration(project.duration)}</Badge> : null}
          {project.width && project.height ? (
            <Badge tone="slate">
              {project.width}×{project.height}
            </Badge>
          ) : null}
          {project.fps ? <Badge tone="slate">{project.fps.toFixed(0)} fps</Badge> : null}
          {project.video_codec ? <Badge tone="slate">{project.video_codec}</Badge> : null}
          {project.audio_codec ? <Badge tone="slate">{project.audio_codec}</Badge> : null}
          {project.language ? <Badge tone="violet">{project.language.toUpperCase()}</Badge> : null}
          <Badge tone="slate">created {formatDate(project.created_at)}</Badge>
        </div>
      </PageHeader>

      {project.error ? (
        <Alert tone="rose" title="Pipeline error">
          {project.error}
        </Alert>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <Card className="overflow-hidden">
          <div className="border-b border-white/[0.07] px-4 py-3">
            <div className="flex items-center gap-2">
              <Film className="h-4 w-4 text-violet-300" />
              <span className="font-display text-sm font-semibold text-white">Source footage</span>
              {project.original_filename ? (
                <span className="truncate text-[11px] text-zinc-500">{truncate(project.original_filename, 44)}</span>
              ) : null}
            </div>
          </div>
          <div className="bg-black">
            <video
              ref={videoRef}
              src={sourceUrl}
              poster={project.thumbnail_url ? fileUrl(project.thumbnail_url) : undefined}
              controls
              playsInline
              preload="metadata"
              className="aspect-video w-full bg-black object-contain"
              {...playback}
            />
          </div>
          <div className="grid grid-cols-2 gap-px bg-white/[0.06] sm:grid-cols-4">
            {[
              { label: "Duration", value: project.duration ? formatDuration(project.duration) : "—" },
              { label: "Resolution", value: project.width && project.height ? `${project.width}×${project.height}` : "—" },
              { label: "Audio", value: project.has_audio ? `${project.audio_codec ?? "audio"} · ${project.audio_channels ?? "?"}ch` : "none" },
              { label: "File size", value: project.size_bytes ? `${(project.size_bytes / 1024 / 1024).toFixed(1)} MB` : "—" },
            ].map((item) => (
              <div key={item.label} className="bg-ink-850 px-3 py-2.5">
                <div className="text-[9px] font-semibold uppercase tracking-[0.14em] text-zinc-600">{item.label}</div>
                <div className="mt-0.5 truncate text-xs text-zinc-300">{item.value}</div>
              </div>
            ))}
          </div>
        </Card>

        <div className="space-y-4">
          <Card className="p-4 sm:p-5">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Pipeline</div>
                <div className="mt-1 font-display text-lg font-semibold text-white">
                  {latest ? latest.message : ready ? "Analysis complete" : "Waiting to start"}
                </div>
              </div>
              <div className="text-right">
                <div className="font-mono text-2xl font-semibold text-white">{latest ? latest.progress.toFixed(0) : ready ? 100 : 0}%</div>
                <div className="text-[10px] text-zinc-500">{latest ? latest.status.replace(/_/g, " ") : project.status}</div>
              </div>
            </div>
            <ProgressBar
              value={latest ? latest.progress : ready ? 100 : 0}
              className="mt-3"
              tone={latest?.status === "FAILED" ? "rose" : latest?.status === "COMPLETED" || ready ? "emerald" : "violet"}
            />
            <div className="mt-4">
              <AnalysisTrack job={latest} />
            </div>
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              <span className="text-[10px] text-zinc-600">
                {latest?.started_at ? `Started ${formatDate(latest.started_at)}` : "Analysis has not started yet."}
              </span>
              {latest ? <JobActions job={latest} /> : null}
            </div>
          </Card>

          {ready ? (
            <Card className="border-emerald-500/20 bg-emerald-500/[0.04] p-4">
              <div className="flex items-start gap-3">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                  <ListChecks className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <div className="text-sm font-semibold text-white">
                    {project.clip_count} clip{project.clip_count === 1 ? "" : "s"} ready for review
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-zinc-400">
                    {project.approved_count} approved · {project.rendered_count} rendered. Approve the moments you trust, then
                    render 1080×1920 MP4s with animated captions.
                  </p>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <Link to={`/review/${project.id}`}>
                      <Button size="sm" variant="success" icon={<ArrowRight className="h-3.5 w-3.5" />}>
                        Open clip studio
                      </Button>
                    </Link>
                    <Link to={`/exports?project=${project.id}`}>
                      <Button size="sm" variant="secondary" icon={<Film className="h-3.5 w-3.5" />}>
                        Exports
                      </Button>
                    </Link>
                  </div>
                </div>
              </div>
            </Card>
          ) : null}

          <Card className="p-4">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-violet-300" />
                <span className="text-xs font-semibold text-zinc-200">Analysis settings</span>
              </div>
              <span className="text-[10px] text-zinc-600">locked per project</span>
            </div>
            <div className="mt-3 grid grid-cols-2 gap-2 text-[11px]">
              <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                <div className="text-zinc-600">Target length</div>
                <div className="mt-0.5 text-zinc-300">
                  {project.settings_json.target_min_sec ?? "?"}–{project.settings_json.target_max_sec ?? "?"}s
                </div>
              </div>
              <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                <div className="text-zinc-600">Max clips</div>
                <div className="mt-0.5 text-zinc-300">{project.settings_json.max_clips ?? "?"}</div>
              </div>
              <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                <div className="text-zinc-600">Style</div>
                <div className="mt-0.5 capitalize text-zinc-300">{project.settings_json.style ?? "auto"}</div>
              </div>
              <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                <div className="text-zinc-600">Scene detection</div>
                <div className="mt-0.5 text-zinc-300">{project.settings_json.use_scene_detection === false ? "off" : "on"}</div>
              </div>
            </div>
            {project.settings_json.prompt ? (
              <p className="mt-2.5 rounded-lg border border-violet-500/15 bg-violet-500/[0.05] px-2.5 py-2 text-[11px] leading-relaxed text-zinc-400">
                “{project.settings_json.prompt}”
              </p>
            ) : null}
          </Card>
        </div>
      </div>

      <FacecamProjectPanel
        projectId={project.id}
        frameUrl={project.thumbnail_url ? fileUrl(project.thumbnail_url) : undefined}
      />

      {transcript.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-10 w-64" />
          <Skeleton className="h-52 w-full" />
        </div>
      ) : transcript.data ? (
        <TranscriptViewer segments={transcript.data.segments} duration={transcript.data.duration} onSeek={seek} />
      ) : null}

      <div>
        <SectionHeader
          title="Job history"
          description="Every run is persisted with its stage, progress and worker log."
          className="mb-3"
          actions={
            <Button
              size="sm"
              variant="ghost"
              icon={<RotateCcw className={cn("h-3.5 w-3.5", jobs.isFetching && "animate-spin")} />}
              onClick={() => void jobs.refetch()}
            >
              Refresh
            </Button>
          }
        />
        {jobs.isLoading ? (
          <div className="space-y-3">
            <Skeleton className="h-36 w-full" />
            <Skeleton className="h-36 w-full" />
          </div>
        ) : (
          <JobList
            jobs={items}
            projectTitles={new Map([[project.id, project.title]])}
            emptyTitle="No jobs yet"
            emptyDescription="Start analysis to queue the first local pipeline run."
          />
        )}
      </div>
    </div>
  );
}

function JobOverview() {
  const jobs = useJobs({ limit: 40 });
  const projects = useProjects({ limit: 100 });

  const projectTitles = new Map((projects.data?.items ?? []).map((project) => [project.id, project.title]));
  const items = jobs.data?.items ?? [];
  const activeJobs = items.filter((job) => isJobActive(job.status));
  const finishedJobs = items.filter((job) => !isJobActive(job.status));

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Processing"
        title="Local pipeline activity"
        description="One background worker runs transcription, LLM detection and rendering sequentially so a 4 GB GPU and 16 GB of RAM are not oversubscribed."
        actions={
          <Link to="/new">
            <Button variant="primary" icon={<Sparkles className="h-4 w-4" />}>
              New project
            </Button>
          </Link>
        }
      />

      <div className="grid gap-3 sm:grid-cols-3">
        {[
          { icon: Activity, label: "Active jobs", value: activeJobs.length, tone: "text-violet-300" },
          { icon: Clock, label: "Completed jobs", value: finishedJobs.filter((job) => job.status === "COMPLETED").length, tone: "text-emerald-300" },
          { icon: Square, label: "Failed / cancelled", value: finishedJobs.filter((job) => job.status === "FAILED" || job.status === "CANCELLED").length, tone: "text-rose-300" },
        ].map((item) => (
          <Card key={item.label} className="flex items-center gap-3 p-4">
            <div className={cn("flex h-9 w-9 items-center justify-center rounded-xl border border-white/10 bg-white/[0.03]", item.tone)}>
              <item.icon className="h-4 w-4" />
            </div>
            <div>
              <div className="font-display text-xl font-semibold text-white">{item.value}</div>
              <div className="text-[10px] uppercase tracking-[0.14em] text-zinc-600">{item.label}</div>
            </div>
          </Card>
        ))}
      </div>

      <div>
        <SectionHeader title="Active" description="Live jobs with real progress from the worker." className="mb-3" />
        {jobs.isLoading ? (
          <Skeleton className="h-40 w-full" />
        ) : (
          <JobList
            jobs={activeJobs}
            projectTitles={projectTitles}
            emptyTitle="Nothing running"
            emptyDescription="Queue a new analysis or render and its progress will appear here."
          />
        )}
      </div>

      <div>
        <SectionHeader title="Recent" description="Finished jobs — open one to inspect its log or retry it." className="mb-3" />
        {finishedJobs.length ? (
          <JobList
            jobs={finishedJobs.slice(0, 12)}
            projectTitles={projectTitles}
            emptyTitle="No finished jobs"
            emptyDescription="Completed and failed runs appear here."
          />
        ) : (
          <EmptyState
            icon={<ListChecks className="h-5 w-5" />}
            title="No job history yet"
            description="Create a project and start analysis to populate the pipeline."
            action={
              <Link to="/new">
                <Button variant="primary">Start a project</Button>
              </Link>
            }
          />
        )}
      </div>
    </div>
  );
}

export function ProcessingPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const project = useProject(projectId);

  if (!projectId) return <JobOverview />;

  if (project.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-24 w-full" />
        <div className="grid gap-5 xl:grid-cols-2">
          <Skeleton className="h-80 w-full" />
          <Skeleton className="h-80 w-full" />
        </div>
      </div>
    );
  }

  if (project.isError || !project.data) {
    return (
      <EmptyState
        icon={<Film className="h-5 w-5" />}
        title="Project not found"
        description={errorMessage(project.error)}
        action={
          <Link to="/processing">
            <Button variant="secondary">Back to processing</Button>
          </Link>
        }
      />
    );
  }

  return <ProjectProcessingView project={project.data} />;
}
