import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  Film,
  Scissors,
  Sparkles,
} from "lucide-react";
import type { Job } from "../lib/types";
import { cn, formatDate, formatDuration } from "../lib/format";
import { ANALYSIS_STAGES, RENDER_STAGES, isJobActive } from "../lib/status";
import { JobActions } from "./JobActions";
import { JobStatusBadge } from "./StatusBadges";
import { Alert, Card, ProgressBar } from "./ui";

const ANALYZE_ORDER = ["QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING_CLIPS", "RANKING_CLIPS", "COMPLETED"];
const RENDER_ORDER = ["QUEUED", "RENDERING", "COMPLETED"];

function stageState(job: Job, status: string, currentStatus: string): "done" | "active" | "pending" | "failed" {
  const order = job.kind === "render" ? RENDER_ORDER : ANALYZE_ORDER;
  if (job.status === "FAILED" || job.status === "CANCELLED") {
    const failedIndex = order.indexOf(job.stage);
    const targetIndex = order.indexOf(status);
    if (failedIndex >= 0 && targetIndex < failedIndex) return "done";
    if (failedIndex >= 0 && targetIndex === failedIndex) return "failed";
    return "pending";
  }
  const currentIndex = order.indexOf(currentStatus);
  const targetIndex = order.indexOf(status);
  if (targetIndex < currentIndex) return "done";
  if (targetIndex === currentIndex) return currentStatus === "COMPLETED" ? "done" : "active";
  return "pending";
}

export function JobCard({
  job,
  projectTitle,
}: {
  job: Job;
  projectTitle?: string;
}) {
  const [showLog, setShowLog] = useState(false);
  const stages = job.kind === "render" ? RENDER_STAGES : ANALYSIS_STAGES;
  const active = isJobActive(job.status);
  const effectiveStatus =
    job.status === "PAUSED"
      ? String((job.payload_json?._pause_state as { stage?: string } | undefined)?.stage || job.stage)
      : job.status;
  const logs = useMemo(() => [...(job.logs ?? [])].slice(-80).reverse(), [job.logs]);

  return (
    <Card className={cn("overflow-hidden", active && "border-violet-500/20")}>
      <div className="p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <div
              className={cn(
                "flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border",
                job.kind === "render"
                  ? "border-ember-500/25 bg-ember-500/10 text-ember-400"
                  : "border-violet-500/25 bg-violet-500/10 text-violet-300",
              )}
            >
              {job.kind === "render" ? <Scissors className="h-4 w-4" /> : <Sparkles className="h-4 w-4" />}
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-display text-sm font-semibold text-white">
                  {job.kind === "render" ? "Render" : "Analysis"}
                </span>
                <JobStatusBadge status={job.status} />
                {job.attempts > 1 ? (
                  <span className="text-[10px] text-zinc-500">attempt {job.attempts}</span>
                ) : null}
              </div>
              {projectTitle ? (
                <Link
                  to={`/processing/${job.project_id}`}
                  className="mt-0.5 block truncate text-xs text-zinc-400 transition hover:text-violet-300"
                >
                  {projectTitle}
                </Link>
              ) : null}
              <div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-zinc-600">
                <span className="font-mono">{job.id}</span>
                <span>·</span>
                <span>{formatDate(job.created_at)}</span>
                {job.started_at && job.finished_at ? (
                  <>
                    <span>·</span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-2.5 w-2.5" />
                      {formatDuration((new Date(job.finished_at).getTime() - new Date(job.started_at).getTime()) / 1000, "compact")}
                    </span>
                  </>
                ) : null}
              </div>
            </div>
          </div>

          <JobActions job={job} />
        </div>

        <div className="mt-4">
          <div className="mb-1.5 flex items-center justify-between gap-3 text-xs">
            <span className={cn("truncate", active ? "text-violet-200" : "text-zinc-400")}>{job.message}</span>
            <span className="shrink-0 font-mono text-[11px] text-zinc-400">{job.progress.toFixed(1)}%</span>
          </div>
          <ProgressBar
            value={job.progress}
            tone={job.status === "FAILED" ? "rose" : job.status === "COMPLETED" ? "emerald" : "violet"}
          />
        </div>

        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
          {stages.map((stage) => {
            const state = stageState(job, stage.status, effectiveStatus);
            return (
              <div
                key={stage.status}
                className={cn(
                  "rounded-lg border px-2.5 py-2",
                  state === "done" && "border-emerald-500/20 bg-emerald-500/[0.06]",
                  state === "active" && "border-violet-500/30 bg-violet-500/[0.08]",
                  state === "failed" && "border-rose-500/30 bg-rose-500/[0.07]",
                  state === "pending" && "border-white/[0.06] bg-white/[0.015]",
                )}
              >
                <div className="flex items-center gap-1.5 text-[10px] font-semibold">
                  {state === "done" ? <Check className="h-3 w-3 text-emerald-400" /> : null}
                  {state === "active" ? <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-violet-400" /> : null}
                  {state === "failed" ? <AlertTriangle className="h-3 w-3 text-rose-400" /> : null}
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

        {job.error ? (
          <Alert tone="rose" title={job.error} className="mt-4">
            {job.hint ? <span>{job.hint}</span> : null}
          </Alert>
        ) : null}

        <div className="mt-3 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-[10px] text-zinc-600">
            <Film className="h-3 w-3" />
            <span>{job.kind === "render" ? "FFmpeg → 1080×1920" : "Whisper → Ollama → ranker"}</span>
          </div>
          <button
            type="button"
            onClick={() => setShowLog((value) => !value)}
            className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[10px] font-medium text-zinc-400 transition hover:bg-white/5 hover:text-white"
          >
            {showLog ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
            {showLog ? "Hide log" : `Log (${job.logs?.length ?? 0})`}
          </button>
        </div>
      </div>

      {showLog ? (
        <div className="border-t border-white/[0.07] bg-black/25 px-4 py-3">
          <div className="max-h-72 space-y-1 overflow-y-auto font-mono text-[10px] leading-relaxed">
            {logs.length === 0 ? (
              <div className="text-zinc-600">No log entries yet.</div>
            ) : (
              logs.map((entry, index) => {
                const level = String(entry.level ?? "INFO").toLowerCase();
                const message = String(entry.message ?? JSON.stringify(entry));
                const extras = Object.entries(entry).filter(([key]) => !["ts", "level", "message"].includes(key));
                return (
                  <div key={`${index}-${message}`} className="flex gap-2">
                    <span className="shrink-0 text-zinc-700">
                      {typeof entry.ts === "number"
                        ? new Date(entry.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
                        : ""}
                    </span>
                    <span
                      className={cn(
                        "shrink-0 uppercase",
                        level === "error" && "text-rose-400",
                        level === "warning" && "text-amber-400",
                        level === "info" && "text-zinc-500",
                        level === "debug" && "text-zinc-700",
                      )}
                    >
                      {level}
                    </span>
                    <span className="min-w-0 text-zinc-300">
                      {message}
                      {extras.length ? (
                        <span className="ml-2 text-zinc-600">
                          {extras.map(([key, value]) => `${key}=${typeof value === "string" ? value : JSON.stringify(value)}`).join(" ")}
                        </span>
                      ) : null}
                    </span>
                  </div>
                );
              })
            )}
          </div>
        </div>
      ) : null}
    </Card>
  );
}
