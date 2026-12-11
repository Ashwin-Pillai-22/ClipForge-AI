import { useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Clock, Film, Play, Scissors } from "lucide-react";
import type { Project } from "../lib/types";
import { fileUrl } from "../lib/api";
import { cn, formatBytes, formatDuration, relativeTime, truncate } from "../lib/format";
import { isJobActive } from "../lib/status";
import { ProjectStatusBadge } from "./StatusBadges";
import { Card, ProgressBar } from "./ui";

export function ProjectCard({ project }: { project: Project }) {
  const [imageFailed, setImageFailed] = useState(false);
  const active = project.latest_job && isJobActive(project.latest_job.status);
  const progress = project.latest_job?.progress ?? 0;
  const reviewable = project.clip_count > 0;

  return (
    <Card hover className="group overflow-hidden">
      <Link to={reviewable ? `/review/${project.id}` : `/processing/${project.id}`} className="block">
        <div className="relative aspect-video overflow-hidden bg-ink-900">
          {project.thumbnail_url && !imageFailed ? (
            <img
              src={fileUrl(project.thumbnail_url)}
              alt=""
              className="h-full w-full object-cover transition duration-500 group-hover:scale-[1.03]"
              loading="lazy"
              onError={() => setImageFailed(true)}
            />
          ) : (
            <div className="flex h-full w-full items-center justify-center bg-[radial-gradient(circle_at_30%_20%,rgba(139,92,246,0.22),transparent_60%),radial-gradient(circle_at_80%_80%,rgba(244,63,94,0.12),transparent_55%)]">
              <Film className="h-8 w-8 text-white/25" />
            </div>
          )}
          <div className="absolute inset-0 bg-gradient-to-t from-ink-950/85 via-transparent to-transparent" />
          <div className="absolute left-3 top-3">
            <ProjectStatusBadge status={project.status} />
          </div>
          {project.duration ? (
            <div className="absolute bottom-3 right-3 rounded-md bg-black/65 px-1.5 py-1 font-mono text-[10px] text-white/90 backdrop-blur">
              {formatDuration(project.duration)}
            </div>
          ) : null}
          {project.rendered_count > 0 ? (
            <div className="absolute bottom-3 left-3 inline-flex items-center gap-1.5 rounded-md bg-emerald-500/15 px-2 py-1 text-[10px] font-semibold text-emerald-300 backdrop-blur">
              <Play className="h-3 w-3" /> {project.rendered_count} rendered
            </div>
          ) : null}
        </div>
      </Link>

      <div className="p-4">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <Link to={reviewable ? `/review/${project.id}` : `/processing/${project.id}`} className="block">
              <h3 className="truncate font-display text-[15px] font-semibold text-white transition group-hover:text-violet-200">
                {project.title}
              </h3>
            </Link>
            <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] text-zinc-500">
              <span className="inline-flex items-center gap-1">
                <Clock className="h-3 w-3" />
                {project.duration ? formatDuration(project.duration) : "no source"}
              </span>
              {project.width && project.height ? <span>{project.width}×{project.height}</span> : null}
              <span>{relativeTime(project.created_at)}</span>
            </div>
          </div>
          <Link
            to={reviewable ? `/review/${project.id}` : `/processing/${project.id}`}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-white/10 text-zinc-400 transition hover:border-violet-400/40 hover:text-white"
            aria-label="Open project"
          >
            <ArrowUpRight className="h-4 w-4" />
          </Link>
        </div>

        {active && project.latest_job ? (
          <div className="mt-3.5 space-y-1.5">
            <div className="flex items-center justify-between text-[10px]">
              <span className="text-violet-300">{truncate(project.latest_job.message, 60)}</span>
              <span className="font-mono text-zinc-400">{Math.round(progress)}%</span>
            </div>
            <ProgressBar value={progress} height="h-1.5" />
          </div>
        ) : (
          <div className="mt-3.5 flex items-center gap-3 border-t border-white/[0.06] pt-3 text-[11px]">
            <span className="inline-flex items-center gap-1.5 text-zinc-400">
              <Scissors className="h-3.5 w-3.5 text-violet-400/70" />
              {project.clip_count} clip{project.clip_count === 1 ? "" : "s"}
            </span>
            <span className={cn("text-zinc-500", project.approved_count > 0 && "text-violet-300")}>
              {project.approved_count} approved
            </span>
            <span className="ml-auto text-zinc-600">{formatBytes(project.size_bytes)}</span>
          </div>
        )}
      </div>
    </Card>
  );
}
