import { useDeferredValue, useState } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  ArrowRight,
  CheckCircle2,
  Clock,
  Film,
  HardDrive,
  Layers,
  PlusCircle,
  RefreshCw,
  Scissors,
  Search,
  Sparkles,
  Wand2,
  Zap,
} from "lucide-react";
import { errorMessage } from "../lib/errors";
import { cn, formatBytes, formatDuration, pluralize } from "../lib/format";
import { useCapabilities, useJobs, useProjects, useStats } from "../lib/queries";
import { isJobActive } from "../lib/status";
import type { Project } from "../lib/types";
import { JobCard } from "../components/JobCard";
import { ProjectCard } from "../components/ProjectCard";
import { StatCard } from "../components/StatCard";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Input,
  PageHeader,
  ProgressBar,
  SectionHeader,
  Skeleton,
  Tabs,
} from "../components/ui";

type Filter = "all" | "ready" | "processing" | "failed";

const pipeline = [
  { icon: Film, label: "Upload", detail: "Local ingest" },
  { icon: Sparkles, label: "Transcribe", detail: "Word-level" },
  { icon: Wand2, label: "Detect", detail: "Local LLM" },
  { icon: Scissors, label: "Render", detail: "1080×1920" },
];

function isProcessing(project: Project): boolean {
  if (project.latest_job && isJobActive(project.latest_job.status)) return true;
  return ["QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "RENDERING", "PAUSED"].includes(project.status);
}

export function DashboardPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search.trim());

  const stats = useStats();
  const projects = useProjects({ limit: 60, search: deferredSearch || undefined });
  const jobs = useJobs({ limit: 8 });
  const capabilities = useCapabilities();

  const items = projects.data?.items ?? [];
  const filtered = items.filter((project) => {
    if (filter === "ready") return project.clip_count > 0 && !isProcessing(project);
    if (filter === "processing") return isProcessing(project);
    if (filter === "failed") return project.status === "FAILED";
    return true;
  });
  const activeJobs = (jobs.data?.items ?? []).filter((job) => isJobActive(job.status));
  const recentJobs = (jobs.data?.items ?? []).filter((job) => !isJobActive(job.status)).slice(0, 2);
  const projectTitles = new Map(items.map((project) => [project.id, project.title]));

  const totalMinutes = stats.data ? stats.data.total_video_seconds / 60 : 0;

  return (
    <div>
      <PageHeader
        eyebrow="Command center"
        title={
          <>
            Turn long footage into <span className="text-gradient">clips that land</span>
          </>
        }
        description="A fully local pipeline: Whisper transcribes, your LLM finds the moments, and FFmpeg renders face-aware vertical clips with animated captions. No media leaves this machine."
        actions={
          <>
            <Link to="/exports">
              <Button variant="secondary" icon={<Film className="h-4 w-4" />}>
                Export library
              </Button>
            </Link>
            <Link to="/new">
              <Button variant="primary" icon={<PlusCircle className="h-4 w-4" />}>
                New project
              </Button>
            </Link>
          </>
        }
      >
        <Card className="relative overflow-hidden p-4 sm:p-5">
          <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_15%_20%,rgba(139,92,246,0.12),transparent_45%),radial-gradient(circle_at_90%_80%,rgba(244,63,94,0.07),transparent_40%)]" />
          <div className="relative flex flex-wrap items-center gap-3 sm:gap-5">
            {pipeline.map((step, index) => (
              <div key={step.label} className="flex items-center gap-3">
                <div className="flex items-center gap-2.5">
                  <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-violet-500/20 bg-violet-500/[0.08] text-violet-300">
                    <step.icon className="h-4 w-4" />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-zinc-200">{step.label}</div>
                    <div className="text-[10px] text-zinc-500">{step.detail}</div>
                  </div>
                </div>
                {index < pipeline.length - 1 ? <ArrowRight className="hidden h-3.5 w-3.5 text-zinc-700 sm:block" /> : null}
              </div>
            ))}
            <div className="ml-auto hidden items-center gap-2 text-[10px] text-zinc-500 sm:flex">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
              Runs on your hardware
            </div>
          </div>
        </Card>
      </PageHeader>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={<Layers className="h-4 w-4" />}
          label="Projects"
          value={stats.data?.projects ?? (stats.isLoading ? "—" : 0)}
          hint={`${stats.data?.videos_processed ?? 0} with source media`}
        />
        <StatCard
          icon={<Scissors className="h-4 w-4" />}
          label="Clips found"
          value={stats.data?.clips_generated ?? (stats.isLoading ? "—" : 0)}
          hint="AI suggestions across all projects"
          accent="sky"
        />
        <StatCard
          icon={<CheckCircle2 className="h-4 w-4" />}
          label="Clips rendered"
          value={stats.data?.clips_rendered ?? (stats.isLoading ? "—" : 0)}
          hint={`${formatDuration(stats.data?.render_seconds ?? 0, "compact")} of FFmpeg work`}
          accent="emerald"
        />
        <StatCard
          icon={<Clock className="h-4 w-4" />}
          label="Footage processed"
          value={totalMinutes >= 60 ? `${(totalMinutes / 60).toFixed(1)}h` : `${totalMinutes.toFixed(0)}m`}
          hint={`${stats.data?.active_jobs ?? 0} active ${pluralize(stats.data?.active_jobs ?? 0, "job")}`}
          accent="amber"
        />
      </div>

      {activeJobs.length > 0 ? (
        <section className="mt-8">
          <SectionHeader
            title="Running now"
            description="Live progress from the local worker. Percentages are derived from completed work, never timers."
            actions={
              <Link to="/processing">
                <Button size="sm" variant="ghost" icon={<Activity className="h-3.5 w-3.5" />}>
                  All jobs
                </Button>
              </Link>
            }
          />
          <div className="mt-3 grid gap-3 xl:grid-cols-2">
            {activeJobs.map((job) => (
              <JobCard key={job.id} job={job} projectTitle={projectTitles.get(job.project_id)} />
            ))}
          </div>
        </section>
      ) : null}

      <div className="mt-8 grid gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <section>
          <SectionHeader
            title="Projects"
            description="Every project stays on disk with its transcript, clip scores and renders."
            actions={
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" />
                <Input
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search projects"
                  className="h-9 w-48 pl-8 text-xs sm:w-60"
                  aria-label="Search projects"
                />
              </div>
            }
          />
          <div className="mt-3">
            <Tabs
              value={filter}
              onChange={setFilter}
              tabs={[
                { value: "all", label: "All", count: items.length },
                { value: "ready", label: "Ready", count: items.filter((project) => project.clip_count > 0 && !isProcessing(project)).length },
                { value: "processing", label: "Processing", count: items.filter(isProcessing).length },
                { value: "failed", label: "Failed", count: items.filter((project) => project.status === "FAILED").length },
              ]}
            />
          </div>

          <div className="mt-4">
            {projects.isLoading ? (
              <div className="grid gap-4 sm:grid-cols-2">
                {Array.from({ length: 4 }).map((_, index) => (
                  <Skeleton key={index} className="h-64" />
                ))}
              </div>
            ) : projects.isError ? (
              <Alert tone="rose" title="Could not load projects">
                {errorMessage(projects.error)}
              </Alert>
            ) : filtered.length === 0 ? (
              <EmptyState
                icon={<Film className="h-5 w-5" />}
                title={search ? "No projects match that search" : "Your studio is empty"}
                description={
                  search
                    ? "Try a different title, or clear the search to see every project."
                    : "Upload a video or paste an authorized URL. ClipForge will transcribe it, detect highlights and prepare vertical clips."
                }
                action={
                  <Link to="/new">
                    <Button variant="primary" icon={<PlusCircle className="h-4 w-4" />}>
                      Create your first project
                    </Button>
                  </Link>
                }
              />
            ) : (
              <div className="grid gap-4 sm:grid-cols-2">
                {filtered.map((project) => (
                  <ProjectCard key={project.id} project={project} />
                ))}
              </div>
            )}
          </div>
        </section>

        <aside className="space-y-4">
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">System readiness</div>
                <div className="mt-0.5 text-sm font-semibold text-white">Local AI stack</div>
              </div>
              <Link to="/processing">
                <Button size="sm" variant="ghost" icon={<RefreshCw className="h-3.5 w-3.5" />} onClick={() => void capabilities.refetch()}>
                  Refresh
                </Button>
              </Link>
            </div>

            {capabilities.isLoading ? (
              <div className="mt-4 space-y-2">
                <Skeleton className="h-10" />
                <Skeleton className="h-10" />
                <Skeleton className="h-10" />
              </div>
            ) : capabilities.isError ? (
              <Alert tone="rose" className="mt-4" title="Capabilities unavailable">
                {errorMessage(capabilities.error)}
              </Alert>
            ) : capabilities.data ? (
              <div className="mt-4 space-y-2.5">
                {[
                  { label: "FFmpeg", ok: capabilities.data.ffmpeg.available, detail: capabilities.data.ffmpeg.detail },
                  {
                    label: "Whisper",
                    ok: capabilities.data.whisper.installed,
                    detail: `${capabilities.data.whisper.model} · ${capabilities.data.whisper.device}/${capabilities.data.whisper.compute_type}`,
                  },
                  {
                    label: "LLM",
                    ok: capabilities.data.llm.healthy,
                    detail: `${capabilities.data.llm.provider} · ${capabilities.data.llm.model}`,
                  },
                ].map((row) => (
                  <div key={row.label} className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.015] px-2.5 py-2">
                    <div className="flex min-w-0 items-center gap-2">
                      <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", row.ok ? "bg-emerald-400" : "bg-rose-400")} />
                      <span className="text-xs text-zinc-300">{row.label}</span>
                    </div>
                    <span className="max-w-[180px] truncate text-right text-[10px] text-zinc-500" title={row.detail}>
                      {row.detail}
                    </span>
                  </div>
                ))}

                <div className="rounded-lg border border-white/[0.06] bg-white/[0.015] p-2.5">
                  <div className="flex items-center justify-between text-[10px] text-zinc-500">
                    <span className="inline-flex items-center gap-1.5">
                      <HardDrive className="h-3 w-3" /> Storage
                    </span>
                    <span>
                      {formatBytes(capabilities.data.storage.free_bytes)} free / {formatBytes(capabilities.data.storage.total_bytes)}
                    </span>
                  </div>
                  <ProgressBar
                    className="mt-2"
                    height="h-1"
                    tone="sky"
                    value={100 - (capabilities.data.storage.free_bytes / Math.max(capabilities.data.storage.total_bytes, 1)) * 100}
                  />
                </div>

                {capabilities.data.setup_hints.length > 0 ? (
                  <Alert tone="amber" title="Setup notes">
                    <ul className="list-disc space-y-1 pl-4">
                      {capabilities.data.setup_hints.slice(0, 3).map((hint) => (
                        <li key={hint}>{hint}</li>
                      ))}
                    </ul>
                  </Alert>
                ) : null}
              </div>
            ) : null}
          </Card>

          <Card className="p-4">
            <div className="flex items-center justify-between">
              <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Recent activity</div>
              <Link to="/processing" className="text-[10px] text-violet-300 hover:text-violet-200">
                View all
              </Link>
            </div>
            {jobs.isLoading ? (
              <div className="mt-3 space-y-2">
                <Skeleton className="h-12" />
                <Skeleton className="h-12" />
              </div>
            ) : recentJobs.length === 0 ? (
              <p className="mt-3 text-xs leading-relaxed text-zinc-500">
                No finished jobs yet. Start a project and the worker log will appear here.
              </p>
            ) : (
              <div className="mt-3 space-y-2">
                {recentJobs.map((job) => (
                  <Link
                    key={job.id}
                    to={`/processing/${job.project_id}`}
                    className="block rounded-lg border border-white/[0.06] bg-white/[0.015] p-2.5 transition hover:border-white/15"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs text-zinc-300">{projectTitles.get(job.project_id) ?? job.project_id}</span>
                      <Badge tone={job.status === "COMPLETED" ? "emerald" : job.status === "FAILED" ? "rose" : "slate"}>
                        {job.status.toLowerCase()}
                      </Badge>
                    </div>
                    <div className="mt-1 truncate text-[10px] text-zinc-600">{job.message}</div>
                  </Link>
                ))}
              </div>
            )}
          </Card>

          <Card className="overflow-hidden">
            <div className="border-b border-white/[0.06] bg-gradient-to-r from-violet-600/15 to-transparent p-4">
              <div className="flex items-center gap-2 text-xs font-semibold text-white">
                <Zap className="h-3.5 w-3.5 text-violet-300" />
                Built for your machine
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
                The worker runs one heavy model at a time. Whisper is unloaded before Ollama starts, so 16 GB of
                RAM is enough for the default 3B model.
              </p>
            </div>
            <div className="grid grid-cols-2 gap-2 p-3 text-[10px] text-zinc-500">
              <div className="rounded-lg bg-white/[0.02] p-2">
                <div className="text-zinc-300">RTX 2050 · 4 GB</div>
                <div>CPU fallback ready</div>
              </div>
              <div className="rounded-lg bg-white/[0.02] p-2">
                <div className="text-zinc-300">Output</div>
                <div>1080×1920 · H.264</div>
              </div>
            </div>
          </Card>
        </aside>
      </div>
    </div>
  );
}
