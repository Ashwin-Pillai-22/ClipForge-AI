import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Copy,
  Download,
  ExternalLink,
  Film,
  FolderArchive,
  HardDrive,
  Play,
  Radio,
  RotateCcw,
  Scissors,
  Search,
  Send,
  Sparkles,
  X,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { usePlaybackReporter } from "../lib/mediaPlayback";
import { cn, formatBytes, formatDate, formatDuration, truncate } from "../lib/format";
import { useExports, useJobs, useProjects } from "../lib/queries";
import { isJobActive } from "../lib/status";
import type { ExportItem } from "../lib/types";
import { useToast } from "../components/Toasts";
import { PublishDialog } from "../components/PublishDialog";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Input,
  PageHeader,
  Select,
  Skeleton,
} from "../components/ui";

function ExportCard({
  item,
  onPreview,
  onRegenerate,
  onCopy,
  onPublish,
  busy,
}: {
  item: ExportItem;
  onPreview: () => void;
  onRegenerate: () => void;
  onCopy: () => void;
  onPublish: () => void;
  busy: boolean;
}) {
  const [imageFailed, setImageFailed] = useState(false);

  return (
    <Card hover className="group flex h-full flex-col overflow-hidden">
      <button type="button" onClick={onPreview} className="relative aspect-[9/16] max-h-[360px] w-full overflow-hidden bg-black text-left">
        {item.thumbnail_url && !imageFailed ? (
          <img
            src={fileUrl(item.thumbnail_url)}
            alt=""
            className="h-full w-full object-cover transition duration-500 group-hover:scale-[1.03]"
            loading="lazy"
            onError={() => setImageFailed(true)}
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center bg-[radial-gradient(circle_at_30%_20%,rgba(139,92,246,0.28),transparent_60%),radial-gradient(circle_at_80%_80%,rgba(244,63,94,0.16),transparent_55%)]">
            <Film className="h-8 w-8 text-white/25" />
          </div>
        )}
        <span className="absolute inset-0 bg-gradient-to-t from-black/70 via-transparent to-transparent" />
        <span className="absolute inset-0 flex items-center justify-center opacity-0 transition group-hover:opacity-100">
          <span className="flex h-12 w-12 items-center justify-center rounded-full border border-white/25 bg-black/50 backdrop-blur">
            <Play className="ml-0.5 h-5 w-5 text-white" />
          </span>
        </span>
        <span className="absolute left-2 top-2 flex flex-wrap gap-1.5">
          <Badge tone="emerald" dot>
            1080×1920
          </Badge>
          {item.is_live ? (
            <Badge tone="sky">
              <Radio className="h-3 w-3" /> Live
            </Badge>
          ) : null}
        </span>
        <span className="absolute bottom-2 right-2 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[10px] text-white/90">
          {formatDuration(item.duration)}
        </span>
      </button>

      <div className="flex flex-1 flex-col p-3.5">
        <h3 className="line-clamp-2 text-[13px] font-semibold leading-snug text-zinc-100">{item.title}</h3>
        <Link
          to={item.is_live ? "/live-clips" : `/review/${item.project_id}`}
          className="mt-1 truncate text-[11px] text-zinc-500 transition hover:text-violet-300"
        >
          {item.project_title}
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-zinc-600">
          <span>{formatBytes(item.file_size)}</span>
          <span>·</span>
          <span>{item.width && item.height ? `${item.width}×${item.height}` : "vertical"}</span>
          <span>·</span>
          <span>{formatDate(item.rendered_at, false)}</span>
        </div>

        <div className="mt-auto flex items-center gap-1.5 pt-3">
          <Button
            size="sm"
            variant="primary"
            icon={<Send className="h-3.5 w-3.5" />}
            className="flex-1"
            onClick={onPublish}
          >
            Publish
          </Button>
          <a href={fileUrl(item.download_url)} download>
            <Button size="sm" variant="secondary" aria-label="Download MP4" title="Download MP4">
              <Download className="h-3.5 w-3.5" />
            </Button>
          </a>
          <Button size="sm" variant="secondary" onClick={onCopy} aria-label="Copy download link" title="Copy download link">
            <Copy className="h-3.5 w-3.5" />
          </Button>
          <Link to={`/editor/${item.clip_id}`}>
            <Button size="sm" variant="secondary" aria-label="Edit clip" title="Edit clip">
              <Scissors className="h-3.5 w-3.5" />
            </Button>
          </Link>
        </div>
        <button
          type="button"
          onClick={onRegenerate}
          disabled={busy}
          className="mt-2 inline-flex items-center justify-center gap-1.5 rounded-lg py-1.5 text-[10px] font-medium text-zinc-500 transition hover:bg-white/[0.04] hover:text-violet-300 disabled:opacity-40"
        >
          <RotateCcw className={cn("h-3 w-3", busy && "animate-spin")} />
          Regenerate with current settings
        </button>
      </div>
    </Card>
  );
}

export function ExportsPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const projectFilter = searchParams.get("project") ?? "";
  const [search, setSearch] = useState("");
  const [preview, setPreview] = useState<ExportItem | null>(null);
  const [publishClipId, setPublishClipId] = useState<string | null>(null);
  const playback = usePlaybackReporter(preview?.clip_id ?? "exports-preview");

  const exportsQuery = useExports(projectFilter || undefined);
  const projects = useProjects({ limit: 100 });
  const jobs = useJobs({ limit: 8 });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["exports"] });
    void queryClient.invalidateQueries({ queryKey: ["clips"] });
    void queryClient.invalidateQueries({ queryKey: ["project"] });
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
  };

  const regenerate = useMutation({
    mutationFn: (item: ExportItem) => api.regenerateExport(item.clip_id),
    onSuccess: (result) => {
      toast.success("Regeneration queued", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not regenerate", errorMessage(error)),
  });

  const items = exportsQuery.data?.items ?? [];
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return items;
    return items.filter((item) => `${item.title} ${item.project_title}`.toLowerCase().includes(needle));
  }, [items, search]);

  const projectOptions = useMemo(
    () => (projects.data?.items ?? []).filter((project) => project.rendered_count > 0 || project.id === projectFilter),
    [projects.data, projectFilter],
  );

  const activeRenders = (jobs.data?.items ?? []).filter((job) => job.kind === "render" && isJobActive(job.status));
  const totalBytes = exportsQuery.data?.total_bytes ?? 0;
  const bundleUrl = `/api/exports/bundle${projectFilter ? `?project_id=${encodeURIComponent(projectFilter)}` : ""}`;

  const copyLink = async (item: ExportItem) => {
    const absolute = new URL(fileUrl(item.download_url), window.location.origin).toString();
    try {
      await navigator.clipboard.writeText(absolute);
      toast.success("Download link copied", truncate(absolute, 80));
    } catch {
      toast.error("Could not copy link", "Your browser blocked clipboard access.");
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Exports"
        title="Your rendered library"
        description="Every MP4 here was produced by FFmpeg on this machine and verified with ffprobe: 1080×1920, H.264, AAC. Download single clips or a ZIP bundle."
        actions={
          <>
            <a href={fileUrl(bundleUrl)} download>
              <Button
                variant="secondary"
                icon={<FolderArchive className="h-4 w-4" />}
                disabled={items.length === 0}
              >
                Download ZIP
              </Button>
            </a>
            <Link to={projectFilter ? `/review/${projectFilter}` : "/review"}>
              <Button variant="primary" icon={<Sparkles className="h-4 w-4" />}>
                Render more clips
              </Button>
            </Link>
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="emerald">{items.length} rendered clips</Badge>
          <Badge tone="slate">{formatBytes(totalBytes)} total</Badge>
          {projectFilter ? <Badge tone="violet">filtered to one project</Badge> : null}
          {activeRenders.length ? <Badge tone="amber">{activeRenders.length} render job(s) running</Badge> : null}
        </div>
      </PageHeader>

      {activeRenders.length ? (
        <Alert tone="amber" title="A render is in progress">
          {activeRenders[0].message} ({activeRenders[0].progress.toFixed(0)}%). Finished clips appear here automatically.
        </Alert>
      ) : null}

      <Card className="flex flex-wrap items-center gap-2.5 p-3">
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" />
          <Input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search exports by title or project…"
            className="h-9 py-1.5 pl-8 text-xs"
          />
        </div>
        <Select
          value={projectFilter}
          onChange={(event) => {
            const value = event.target.value;
            const next = new URLSearchParams(searchParams);
            if (value) next.set("project", value);
            else next.delete("project");
            setSearchParams(next, { replace: true });
          }}
          className="h-9 w-full py-1.5 text-xs sm:w-64"
        >
          <option value="">All projects</option>
          {projectOptions.map((project) => (
            <option key={project.id} value={project.id}>
              {project.title}
            </option>
          ))}
        </Select>
        {projectFilter ? (
          <Button
            size="sm"
            variant="ghost"
            icon={<X className="h-3.5 w-3.5" />}
            onClick={() => {
              const next = new URLSearchParams(searchParams);
              next.delete("project");
              setSearchParams(next, { replace: true });
            }}
          >
            Clear
          </Button>
        ) : null}
        <div className="flex items-center gap-1.5 rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-[10px] text-zinc-500">
          <HardDrive className="h-3.5 w-3.5" />
          local storage
        </div>
      </Card>

      {exportsQuery.isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          <Skeleton className="h-96 w-full" />
          <Skeleton className="h-96 w-full" />
          <Skeleton className="h-96 w-full" />
          <Skeleton className="h-96 w-full" />
        </div>
      ) : exportsQuery.isError ? (
        <Alert tone="rose" title="Could not load exports">
          {errorMessage(exportsQuery.error)}
        </Alert>
      ) : filtered.length === 0 ? (
        <EmptyState
          icon={<Film className="h-5 w-5" />}
          title={items.length ? "No exports match your search" : "No rendered clips yet"}
          description={
            items.length
              ? "Try a different search term or clear the project filter."
              : "Approve clips in the review studio and queue a render. Finished 1080×1920 MP4s will be listed here with downloads."
          }
          action={
            items.length ? (
              <Button variant="secondary" onClick={() => setSearch("")}>
                Clear search
              </Button>
            ) : (
              <Link to={projectFilter ? `/review/${projectFilter}` : "/review"}>
                <Button variant="primary">Open clip studio</Button>
              </Link>
            )
          }
        />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {filtered.map((item) => (
            <ExportCard
              key={item.clip_id}
              item={item}
              busy={regenerate.isPending && regenerate.variables?.clip_id === item.clip_id}
              onPreview={() => setPreview(item)}
              onCopy={() => void copyLink(item)}
              onPublish={() => setPublishClipId(item.clip_id)}
              onRegenerate={() => regenerate.mutate(item)}
            />
          ))}
        </div>
      )}

      {preview ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-black/80 backdrop-blur-sm" onClick={() => setPreview(null)} aria-hidden />
          <div className="relative z-10 w-full max-w-sm">
            <div className="mb-2 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-white">{preview.title}</div>
                <div className="truncate text-[11px] text-zinc-500">
                  {preview.project_title}
                  {preview.is_live ? " · Live stream" : ""}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setPreview(null)}
                className="rounded-lg border border-white/15 bg-black/40 p-1.5 text-zinc-300 transition hover:text-white"
                aria-label="Close preview"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <video
              key={preview.clip_id}
              src={fileUrl(preview.video_url)}
              poster={preview.thumbnail_url ? fileUrl(preview.thumbnail_url) : undefined}
              controls
              playsInline
              preload="metadata"
              className="aspect-[9/16] w-full rounded-2xl border border-white/15 bg-black object-contain"
              {...playback}
            />
            <div className="mt-2 flex gap-2">
              <a href={fileUrl(preview.download_url)} download className="flex-1">
                <Button variant="primary" className="w-full" icon={<Download className="h-4 w-4" />}>
                  Download MP4
                </Button>
              </a>
              <Link to={`/editor/${preview.clip_id}`}>
                <Button variant="secondary" icon={<ExternalLink className="h-4 w-4" />}>
                  Edit
                </Button>
              </Link>
            </div>
          </div>
        </div>
      ) : null}

      {publishClipId ? (
        <PublishDialog
          open
          clipId={publishClipId}
          onClose={() => setPublishClipId(null)}
          onQueued={() => {
            void queryClient.invalidateQueries({ queryKey: ["publish-jobs"] });
          }}
        />
      ) : null}
    </div>
  );
}
