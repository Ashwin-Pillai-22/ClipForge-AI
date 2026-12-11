import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Film,
  Instagram,
  RotateCcw,
  Send,
  Settings2,
  X,
  XCircle,
  Youtube,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatDate, relativeTime, truncate } from "../lib/format";
import { usePublishJobs } from "../lib/queries";
import { PUBLISH_STATUS, isPublishActive, publishJobMeta } from "../lib/status";
import type { PublishJob, PublishStatus, SocialPlatform } from "../lib/types";
import { useToast } from "../components/Toasts";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  ProgressBar,
  Select,
  Skeleton,
  Tabs,
} from "../components/ui";

type StatusFilter = "all" | "active" | "published" | "failed";

const PLATFORM_ICON: Record<SocialPlatform, typeof Youtube> = {
  youtube: Youtube,
  instagram: Instagram,
};

const PLATFORM_LABEL: Record<SocialPlatform, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
};

const PLATFORM_ACCENT: Record<SocialPlatform, string> = {
  youtube: "text-red-400 border-red-500/25 bg-red-500/[0.08]",
  instagram: "text-pink-400 border-pink-500/25 bg-pink-500/[0.08]",
};

function StatusIcon({ status }: { status: PublishStatus }) {
  if (status === "PUBLISHED") return <CheckCircle2 className="h-3.5 w-3.5" />;
  if (status === "FAILED") return <XCircle className="h-3.5 w-3.5" />;
  if (status === "CANCELLED") return <X className="h-3.5 w-3.5" />;
  if (status === "QUEUED") return <Clock className="h-3.5 w-3.5" />;
  return <Send className="h-3.5 w-3.5" />;
}

function JobRow({
  job,
  onRetry,
  onCancel,
  retrying,
  cancelling,
}: {
  job: PublishJob;
  onRetry: () => void;
  onCancel: () => void;
  retrying: boolean;
  cancelling: boolean;
}) {
  const meta = publishJobMeta(job.status, job.stage);
  const Icon = PLATFORM_ICON[job.platform];
  const active = isPublishActive(job.status);
  const progress = Math.round(Math.max(0, Math.min(1, job.progress)) * 100);
  const progressTone =
    job.stage === "RETRY_WAIT" ? "amber" : job.stage === "RESUMING" ? "sky" : job.status === "PROCESSING" ? "sky" : "violet";
  const publishedTitle = (job.display_title ?? "").trim();

  return (
    <div className="rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
      {job.clip_thumbnail_url ? (
        <img
          src={fileUrl(job.clip_thumbnail_url)}
          alt=""
          className="mb-2.5 h-28 w-full rounded-lg border border-white/[0.06] object-cover"
          loading="lazy"
        />
      ) : null}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className={cn(
              "flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border",
              PLATFORM_ACCENT[job.platform],
            )}
          >
            <Icon className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-semibold text-zinc-200">{PLATFORM_LABEL[job.platform]}</span>
              <Badge tone={meta.tone} dot>
                <StatusIcon status={job.status} />
                {meta.label}
              </Badge>
              {job.editing_preset ? <Badge tone="violet">{job.editing_preset.replace("_", " ")}</Badge> : null}
              {job.retry_count > 0 ? <Badge tone="slate">retry #{job.retry_count}</Badge> : null}
            </div>
            <div className="mt-0.5 truncate text-[11px] text-zinc-500">
              {job.account_display_name || job.account_username || job.account_label || "Account removed"}
            </div>
            {publishedTitle ? (
              <div className="mt-1 truncate text-[11px] text-zinc-400" title={publishedTitle}>
                {truncate(publishedTitle, 72)}
              </div>
            ) : null}
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          {job.remote_url ? (
            <a href={job.remote_url} target="_blank" rel="noreferrer">
              <Button size="sm" variant="success" icon={<ExternalLink className="h-3.5 w-3.5" />}>
                Open post
              </Button>
            </a>
          ) : null}
          {job.can_retry ? (
            <Button
              size="sm"
              variant="secondary"
              icon={<RotateCcw className={cn("h-3.5 w-3.5", retrying && "animate-spin")} />}
              loading={retrying}
              onClick={onRetry}
            >
              Retry
            </Button>
          ) : null}
          {job.can_cancel ? (
            <Button size="sm" variant="ghost" loading={cancelling} onClick={onCancel}>
              Cancel
            </Button>
          ) : null}
        </div>
      </div>

      {active ? (
        <div className="mt-2.5">
          <div className="mb-1 flex items-center justify-between gap-2 text-[10px] text-zinc-500">
            <span className="truncate">{job.message || meta.description}</span>
            <span className="shrink-0 font-mono text-violet-300">{progress}%</span>
          </div>
          <ProgressBar value={progress} height="h-1.5" tone={progressTone} />
        </div>
      ) : null}

      {job.status === "FAILED" || job.status === "CANCELLED" ? (
        <div className="mt-2 rounded-lg border border-rose-500/20 bg-rose-500/[0.05] p-2 text-[11px] leading-relaxed text-rose-200">
          <div className="flex items-start gap-1.5">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>
              {job.error || meta.description}
              {job.hint ? <span className="mt-1 block text-rose-300/80">{job.hint}</span> : null}
            </span>
          </div>
          {job.error_code ? (
            <div className="mt-1 font-mono text-[9px] uppercase tracking-wide text-rose-300/60">{job.error_code}</div>
          ) : null}
        </div>
      ) : null}

      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-zinc-600">
        <span>{formatDate(job.published_at ?? job.finished_at ?? job.created_at)}</span>
        {job.attempts > 0 ? <span>· {job.attempts} attempt(s)</span> : null}
        {job.next_attempt_at ? <span>· next attempt {relativeTime(job.next_attempt_at)}</span> : null}
        {job.remote_id ? <span className="truncate font-mono">· {truncate(job.remote_id, 24)}</span> : null}
      </div>
    </div>
  );
}

export function PublishingPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [platform, setPlatform] = useState<SocialPlatform | "">("");

  const jobsQuery = usePublishJobs({ platform: platform || undefined, limit: 100 });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["publish-jobs"] });
    void queryClient.invalidateQueries({ queryKey: ["publish-defaults"] });
  };

  const retry = useMutation({
    mutationFn: (jobId: string) => api.retryPublishJob(jobId),
    onSuccess: (job) => {
      toast.success("Retry queued", `${PLATFORM_LABEL[job.platform]} will resume from the last confirmed step.`);
      invalidate();
    },
    onError: (error) => toast.error("Could not retry", errorMessage(error)),
  });

  const cancel = useMutation({
    mutationFn: (jobId: string) => api.cancelPublishJob(jobId),
    onSuccess: (job) => {
      toast.info("Cancel requested", job.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not cancel", errorMessage(error)),
  });

  const items = useMemo(() => jobsQuery.data?.items ?? [], [jobsQuery.data]);

  const counts = useMemo(() => {
    const result = { all: items.length, active: 0, published: 0, failed: 0 };
    for (const job of items) {
      if (isPublishActive(job.status)) result.active += 1;
      else if (job.status === "PUBLISHED") result.published += 1;
      else result.failed += 1;
    }
    return result;
  }, [items]);

  const filtered = useMemo(() => {
    if (statusFilter === "active") return items.filter((job) => isPublishActive(job.status));
    if (statusFilter === "published") return items.filter((job) => job.status === "PUBLISHED");
    if (statusFilter === "failed") return items.filter((job) => job.status === "FAILED" || job.status === "CANCELLED");
    return items;
  }, [items, statusFilter]);

  const groups = useMemo(() => {
    const map = new Map<string, PublishJob[]>();
    for (const job of filtered) {
      const list = map.get(job.clip_id) ?? [];
      list.push(job);
      map.set(job.clip_id, list);
    }
    return [...map.entries()];
  }, [filtered]);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Publishing"
        title="Publishing history"
        description="Every upload job for this workspace. YouTube and Instagram run independently: one can succeed while the other fails, and Retry only re-runs the failed platform without duplicating a published video."
        actions={
          <Link to="/exports">
            <Button variant="secondary" icon={<Film className="h-4 w-4" />}>
              Rendered clips
            </Button>
          </Link>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="emerald" dot>
            {counts.published} published
          </Badge>
          <Badge tone="violet">{counts.active} in progress</Badge>
          <Badge tone="rose">{counts.failed} need attention</Badge>
        </div>
      </PageHeader>

      <Card className="flex flex-wrap items-center gap-2.5 p-3">
        <Tabs<StatusFilter>
          value={statusFilter}
          onChange={setStatusFilter}
          tabs={[
            { value: "all", label: "All", count: counts.all },
            { value: "active", label: "In progress", count: counts.active },
            { value: "published", label: "Published", count: counts.published },
            { value: "failed", label: "Failed", count: counts.failed },
          ]}
          className="min-w-0 flex-1"
        />
        <Select
          value={platform}
          onChange={(event) => setPlatform(event.target.value as SocialPlatform | "")}
          className="h-9 w-full py-1.5 text-xs sm:w-44"
        >
          <option value="">All platforms</option>
          <option value="youtube">YouTube</option>
          <option value="instagram">Instagram</option>
        </Select>
        <Link to="/settings" className="shrink-0">
          <Button size="sm" variant="ghost" icon={<Settings2 className="h-3.5 w-3.5" />}>
            Accounts
          </Button>
        </Link>
      </Card>

      {jobsQuery.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-40 w-full" />
          <Skeleton className="h-40 w-full" />
        </div>
      ) : jobsQuery.isError ? (
        <Alert tone="rose" title="Could not load publishing history">
          {errorMessage(jobsQuery.error)}
        </Alert>
      ) : filtered.length === 0 ? (
        <EmptyState
          icon={<Send className="h-5 w-5" />}
          title={items.length ? "No jobs match this filter" : "Nothing published yet"}
          description={
            items.length
              ? "Try a different status or platform filter."
              : "Render a clip, open it in the editor, and press Publish to send it to YouTube Shorts and/or Instagram Reels. Progress and platform URLs appear here."
          }
          action={
            items.length ? (
              <Button variant="secondary" onClick={() => { setStatusFilter("all"); setPlatform(""); }}>
                Clear filters
              </Button>
            ) : (
              <Link to="/exports">
                <Button variant="primary">Open rendered clips</Button>
              </Link>
            )
          }
        />
      ) : (
        <div className="space-y-4">
          {groups.map(([clipId, jobs]) => {
            const first = jobs[0];
            const published = jobs.filter((job) => job.status === "PUBLISHED");
            const active = jobs.some((job) => isPublishActive(job.status));
            const failed = jobs.some((job) => job.status === "FAILED");
            return (
              <Card key={clipId} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    {first.clip_thumbnail_url ? (
                      <img
                        src={fileUrl(first.clip_thumbnail_url)}
                        alt=""
                        className="h-16 w-10 shrink-0 rounded-lg border border-white/10 object-cover"
                      />
                    ) : (
                      <div className="flex h-16 w-10 shrink-0 items-center justify-center rounded-lg border border-white/10 bg-ink-800">
                        <Film className="h-4 w-4 text-white/25" />
                      </div>
                    )}
                    <div className="min-w-0">
                      <h3 className="line-clamp-2 text-sm font-semibold text-zinc-100">
                        {first.display_title || first.clip_title}
                      </h3>
                      <div className="mt-0.5 truncate text-[11px] text-zinc-500">
                        {first.display_title ? `${first.clip_title} · ` : ""}
                        {first.project_title || "Project removed"}
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        {jobs.map((job) => (
                          <Badge key={job.id} tone={PUBLISH_STATUS[job.status].tone} dot>
                            {PLATFORM_LABEL[job.platform]} · {PUBLISH_STATUS[job.status].label}
                          </Badge>
                        ))}
                        {active ? <Badge tone="violet">live</Badge> : null}
                        {failed ? <Badge tone="rose">attention</Badge> : null}
                      </div>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {published.length ? (
                      <Badge tone="emerald">
                        <CheckCircle2 className="h-3 w-3" /> {published.length} live
                      </Badge>
                    ) : null}
                    <Link to={`/editor/${clipId}`}>
                      <Button size="sm" variant="secondary" icon={<ExternalLink className="h-3.5 w-3.5" />}>
                        Open clip
                      </Button>
                    </Link>
                  </div>
                </div>

                <div className="mt-3 grid gap-2 lg:grid-cols-2">
                  {jobs.map((job) => (
                    <JobRow
                      key={job.id}
                      job={job}
                      retrying={retry.isPending && retry.variables === job.id}
                      cancelling={cancel.isPending && cancel.variables === job.id}
                      onRetry={() => retry.mutate(job.id)}
                      onCancel={() => cancel.mutate(job.id)}
                    />
                  ))}
                </div>

                <div className="mt-2 text-[10px] text-zinc-600">
                  Latest activity {relativeTime(first.created_at)}
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
