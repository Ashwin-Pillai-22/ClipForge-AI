import { useDeferredValue, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Clapperboard,
  Download,
  ExternalLink,
  Film,
  Pencil,
  Play,
  Radio,
  RotateCcw,
  Scissors,
  Search,
  Send,
  SlidersHorizontal,
  Trash2,
  Type,
  X,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { usePlaybackReporter } from "../lib/mediaPlayback";
import { cn, formatBytes, formatDuration, formatScore, relativeTime } from "../lib/format";
import { LIVE_PLATFORM_SHORT, formatOffset, potentialLabel, potentialTone } from "../lib/live";
import { useLiveClips } from "../lib/queries";
import {
  LIVE_CLIP_STATUS,
  LIVE_PROCESSING_STATUS,
  editingStatusMeta,
  liveScoreTone,
} from "../lib/status";
import type { LiveClip, LivePlatform } from "../lib/types";
import { PublishDialog } from "../components/PublishDialog";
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
  Modal,
  PageHeader,
  Select,
  Skeleton,
  Tabs,
} from "../components/ui";

type PlatformFilter = "all" | LivePlatform;
type SortOption = "recent" | "score" | "oldest";

const SORT_LABELS: Record<SortOption, string> = {
  recent: "Most recent",
  score: "Highest score",
  oldest: "Oldest first",
};

function renderState(clip: LiveClip): { label: string; tone: "amber" | "rose" } | null {
  const status = clip.render_status ?? clip.clip_status;
  if (status === "RENDERING") return { label: "Rendering", tone: "amber" };
  if (status === "FAILED" || clip.render_error) return { label: "Render failed", tone: "rose" };
  return null;
}

function isRendering(clip: LiveClip): boolean {
  return clip.render_status === "RENDERING" || clip.clip_status === "RENDERING";
}

function RenderStateBadge({ clip }: { clip: LiveClip }) {
  const render = renderState(clip);
  if (!render) return null;
  return (
    <Badge tone={render.tone} dot>
      {render.label}
    </Badge>
  );
}

function ClipCard({
  clip,
  onPreview,
  onRename,
  onDelete,
  onRender,
  onPublish,
  onRetry,
  rendering,
  retrying,
}: {
  clip: LiveClip;
  onPreview: () => void;
  onRename: () => void;
  onDelete: () => void;
  onRender: () => void;
  onPublish: () => void;
  onRetry: () => void;
  rendering: boolean;
  retrying: boolean;
}) {
  const status = LIVE_CLIP_STATUS[clip.status as keyof typeof LIVE_CLIP_STATUS] ?? LIVE_CLIP_STATUS.PROCESSING;
  const processing =
    LIVE_PROCESSING_STATUS[clip.processing_status as keyof typeof LIVE_PROCESSING_STATUS] ??
    LIVE_PROCESSING_STATUS.QUEUED;
  const rendered = Boolean(clip.rendered_video_url);
  const playable = Boolean(clip.rendered_video_url || clip.video_url);
  const editable = clip.status === "READY";
  const renderInProgress = isRendering(clip);

  return (
    <Card hover className="flex flex-col overflow-hidden">
      <button
        type="button"
        onClick={onPreview}
        disabled={!playable}
        className="group relative block aspect-video w-full overflow-hidden bg-ink-800 text-left disabled:cursor-default"
        aria-label={playable ? `Preview ${clip.title}` : "Preview not available yet"}
      >
        {clip.thumbnail_url ? (
          <img
            src={fileUrl(clip.thumbnail_url)}
            alt=""
            className="h-full w-full object-cover transition duration-500 group-hover:scale-[1.03]"
            loading="lazy"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-ink-800 to-ink-950 text-zinc-600">
            <Film className="h-7 w-7" />
          </div>
        )}
        <div className="absolute inset-0 bg-gradient-to-t from-black/70 via-transparent to-transparent" />
        <div className="absolute left-2.5 top-2.5 flex flex-wrap items-center gap-1.5">
          <Badge tone={liveScoreTone(clip.viral_score)}>{formatScore(clip.viral_score)}</Badge>
          {potentialLabel(clip.potential) ? (
            <Badge tone={potentialTone(clip.potential)}>{potentialLabel(clip.potential)}</Badge>
          ) : null}
          <Badge tone={status.tone} dot>
            {clip.status === "PROCESSING" ? processing.label : status.label}
          </Badge>
          <RenderStateBadge clip={clip} />
          <Badge tone={editingStatusMeta(clip.editing_status).tone} dot>
            {editingStatusMeta(clip.editing_status).label}
          </Badge>
        </div>
        <div className="absolute bottom-2.5 right-2.5 flex items-center gap-1.5">
          {rendered ? <Badge tone="emerald">Rendered</Badge> : null}
          <span className="rounded bg-black/75 px-1.5 py-0.5 text-[10px] font-medium text-zinc-100">
            {formatDuration(clip.duration)}
          </span>
        </div>
        {playable ? (
          <span className="absolute inset-0 flex items-center justify-center opacity-0 transition group-hover:opacity-100">
            <span className="flex h-12 w-12 items-center justify-center rounded-full bg-black/65 text-white backdrop-blur">
              <Play className="h-5 w-5 translate-x-0.5" />
            </span>
          </span>
        ) : null}
      </button>

      <div className="flex flex-1 flex-col gap-3 p-4">
        <div className="min-w-0">
          <div className="flex items-start justify-between gap-2">
            <h3 className="min-w-0 flex-1 truncate font-display text-sm font-semibold text-white" title={clip.title}>
              {clip.title}
            </h3>
            <IconButton label="Rename clip" onClick={onRename} className="h-7 w-7 shrink-0">
              <Pencil className="h-3.5 w-3.5" />
            </IconButton>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-zinc-500">
            <span className="rounded bg-white/[0.05] px-1.5 py-0.5 font-medium text-zinc-300">
              {LIVE_PLATFORM_SHORT[clip.platform as LivePlatform] ?? clip.platform}
            </span>
            <span className="font-mono">{formatOffset(clip.start_offset)}</span>
            <span aria-hidden>·</span>
            <span>{clip.mode === "auto" ? "auto-clip" : "manual"}</span>
            <span aria-hidden>·</span>
            <span>{relativeTime(clip.created_at)}</span>
          </div>
          <div className="mt-1 truncate text-[11px] text-zinc-500" title={clip.stream_title}>
            {clip.stream_title}
          </div>
        </div>

        {clip.reason ? (
          <p className="line-clamp-2 text-[11px] leading-relaxed text-zinc-400">{clip.reason}</p>
        ) : null}

        {clip.processing_error ? (
          <p className="rounded-lg border border-rose-500/20 bg-rose-500/[0.06] px-2 py-1.5 text-[10px] leading-relaxed text-rose-300">
            {clip.processing_error}
          </p>
        ) : null}

        {clip.render_error ? (
          <p className="rounded-lg border border-rose-500/20 bg-rose-500/[0.06] px-2 py-1.5 text-[10px] leading-relaxed text-rose-300">
            Render failed: {clip.render_error}
          </p>
        ) : null}

        <div className="mt-auto space-y-2">
          <div className="flex flex-wrap gap-1.5">
            <Button size="sm" variant="secondary" disabled={!playable} onClick={onPreview} icon={<Play className="h-3.5 w-3.5" />}>
              Preview
            </Button>
            <a href={fileUrl(clip.download_url)} download>
              <Button size="sm" variant="ghost" icon={<Download className="h-3.5 w-3.5" />}>
                Download
              </Button>
            </a>
            {clip.status === "FAILED" ? (
              <Button
                size="sm"
                variant="ghost"
                loading={retrying}
                onClick={onRetry}
                icon={<RotateCcw className="h-3.5 w-3.5" />}
              >
                Retry
              </Button>
            ) : null}
            <IconButton label="Delete clip" onClick={onDelete} className="ml-auto h-8 w-8 hover:text-rose-300">
              <Trash2 className="h-3.5 w-3.5" />
            </IconButton>
          </div>
          <div className="flex flex-wrap gap-1.5 border-t border-white/[0.06] pt-2">
            <Link to={`/editor/${clip.clip_id}`} className={cn(!editable && "pointer-events-none opacity-40")}>
              <Button size="sm" variant="ghost" icon={<SlidersHorizontal className="h-3.5 w-3.5" />}>
                Edit
              </Button>
            </Link>
            <Link to={`/editor/${clip.clip_id}`} className={cn(!editable && "pointer-events-none opacity-40")}>
              <Button size="sm" variant="ghost" icon={<Type className="h-3.5 w-3.5" />}>
                Captions
              </Button>
            </Link>
            <Button
              size="sm"
              variant="ghost"
              loading={rendering || renderInProgress}
              disabled={!editable || rendering || renderInProgress}
              onClick={onRender}
              icon={<Scissors className="h-3.5 w-3.5" />}
            >
              {renderInProgress ? "Rendering" : rendered ? "Re-render" : "Render"}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!rendered || renderInProgress}
              onClick={onPublish}
              title={
                renderInProgress
                  ? "Wait for the render to finish"
                  : rendered
                    ? "Publish this clip"
                    : "Render the clip before publishing"
              }
              icon={<Send className="h-3.5 w-3.5" />}
            >
              Publish
            </Button>
          </div>
          {clip.size_bytes ? (
            <div className="text-[10px] text-zinc-600">{formatBytes(clip.size_bytes)} source capture</div>
          ) : null}
        </div>
      </div>
    </Card>
  );
}

export function LiveClipsPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const sessionFilter = searchParams.get("session");

  const [platform, setPlatform] = useState<PlatformFilter>("all");
  const [sort, setSort] = useState<SortOption>("recent");
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(60);
  const [preview, setPreview] = useState<LiveClip | null>(null);
  const playback = usePlaybackReporter(preview?.id ?? "live-clips-preview");
  const [rename, setRename] = useState<LiveClip | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [deleting, setDeleting] = useState<LiveClip | null>(null);
  const [publishClip, setPublishClip] = useState<LiveClip | null>(null);

  const deferredSearch = useDeferredValue(search);
  const params = useMemo(
    () => ({
      platform,
      session_id: sessionFilter ?? undefined,
      search: deferredSearch.trim() || undefined,
      sort,
      limit,
    }),
    [deferredSearch, limit, platform, sessionFilter, sort],
  );

  const clipsQuery = useLiveClips(params);
  const items = clipsQuery.data?.items ?? [];
  const total = clipsQuery.data?.total ?? 0;

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["live-clips"] });
    void queryClient.invalidateQueries({ queryKey: ["live-sessions"] });
    void queryClient.invalidateQueries({ queryKey: ["live-dashboard"] });
    void queryClient.invalidateQueries({ queryKey: ["exports"] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
  };

  const renameClip = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => api.renameLiveClip(id, title),
    onSuccess: (clip) => {
      toast.success("Clip renamed", clip.title);
      setRename(null);
      invalidate();
    },
    onError: (error) => toast.error("Could not rename clip", errorMessage(error)),
  });

  const deleteClip = useMutation({
    mutationFn: (id: string) => api.deleteLiveClip(id),
    onSuccess: () => {
      toast.success("Clip deleted", "The capture, thumbnail and hidden project were removed.");
      setDeleting(null);
      invalidate();
    },
    onError: (error) => toast.error("Could not delete clip", errorMessage(error)),
  });

  const renderClip = useMutation({
    mutationFn: (clip: LiveClip) => api.renderClip(clip.clip_id),
    onSuccess: () => {
      toast.success("Render queued", "The existing editor pipeline renders this clip with your settings.");
      invalidate();
    },
    onError: (error) => toast.error("Could not start render", errorMessage(error)),
  });

  const retryClip = useMutation({
    mutationFn: (id: string) => api.retryLiveClip(id),
    onSuccess: () => {
      toast.success("Retry queued", "The worker will prepare this clip again.");
      invalidate();
    },
    onError: (error) => toast.error("Could not retry clip", errorMessage(error)),
  });

  const hasFilters = platform !== "all" || Boolean(sessionFilter) || Boolean(search.trim());

  const clearFilters = () => {
    setPlatform("all");
    setSearch("");
    setSort("recent");
    if (sessionFilter) setSearchParams({});
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Live library"
        title="Live Clips"
        description="Every auto-detected and manual live capture. Preview, download, rename, edit captions, render and publish using the same pipeline as regular clips."
        actions={
          <Link to="/live">
            <Button variant="primary" icon={<Radio className="h-4 w-4" />}>
              Clip from live
            </Button>
          </Link>
        }
      />

      {sessionFilter ? (
        <Alert
          tone="sky"
          title="Filtered to one stream"
          icon={<Clapperboard className="h-4 w-4" />}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-xs">{sessionFilter}</span>
            <button
              type="button"
              className="inline-flex items-center gap-1 text-xs font-medium text-sky-200 hover:text-white"
              onClick={() => setSearchParams({})}
            >
              <X className="h-3.5 w-3.5" /> Clear stream filter
            </button>
          </div>
        </Alert>
      ) : null}

      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <Tabs<PlatformFilter>
          value={platform}
          onChange={(value) => setPlatform(value)}
          tabs={[
            { value: "all", label: "All platforms" },
            { value: "youtube", label: "YouTube" },
            { value: "twitch", label: "Twitch" },
            { value: "hls", label: "HLS" },
          ]}
        />
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <div className="relative min-w-[220px] flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-500" />
            <Input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search title, stream or reason"
              className="pl-9"
              aria-label="Search live clips"
            />
          </div>
          <Select
            value={sort}
            onChange={(event) => setSort(event.target.value as SortOption)}
            aria-label="Sort live clips"
            className="sm:w-[180px]"
          >
            {(Object.keys(SORT_LABELS) as SortOption[]).map((value) => (
              <option key={value} value={value}>
                {SORT_LABELS[value]}
              </option>
            ))}
          </Select>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
        <span>
          {clipsQuery.isLoading ? "Loading clips…" : `${items.length} of ${total} clip${total === 1 ? "" : "s"}`}
          {hasFilters ? " after filters" : ""}
        </span>
        {hasFilters ? (
          <button type="button" onClick={clearFilters} className="inline-flex items-center gap-1 text-violet-300 hover:text-violet-200">
            <X className="h-3 w-3" /> Clear filters
          </button>
        ) : null}
      </div>

      {clipsQuery.isError ? (
        <Alert tone="rose" title="Could not load live clips">
          {errorMessage(clipsQuery.error)}
        </Alert>
      ) : clipsQuery.isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          <Skeleton className="h-[420px] w-full" />
          <Skeleton className="h-[420px] w-full" />
          <Skeleton className="h-[420px] w-full" />
        </div>
      ) : items.length ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {items.map((clip) => (
              <ClipCard
                key={clip.id}
                clip={clip}
                rendering={renderClip.isPending && renderClip.variables?.id === clip.id}
                retrying={retryClip.isPending && retryClip.variables === clip.id}
                onPreview={() => setPreview(clip)}
                onRename={() => {
                  setRename(clip);
                  setRenameTitle(clip.title);
                }}
                onDelete={() => setDeleting(clip)}
                onRender={() => renderClip.mutate(clip)}
                onPublish={() => setPublishClip(clip)}
                onRetry={() => retryClip.mutate(clip.id)}
              />
            ))}
          </div>
          {items.length < total ? (
            <div className="flex justify-center pt-2">
              <Button variant="secondary" onClick={() => setLimit((value) => value + 60)}>
                Load more clips
              </Button>
            </div>
          ) : null}
        </>
      ) : (
        <EmptyState
          icon={<Film className="h-5 w-5" />}
          title={hasFilters ? "No clips match these filters" : "No live clips yet"}
          description={
            hasFilters
              ? "Try a different platform, search term or clear the filters. The stream filter may point at a session with no clips."
              : "Connect a live stream and let ChatPulse detect a moment, or capture a manual clip from the live dashboard."
          }
          action={
            hasFilters ? (
              <Button variant="secondary" onClick={clearFilters} icon={<X className="h-4 w-4" />}>
                Clear filters
              </Button>
            ) : (
              <Link to="/live">
                <Button variant="primary" icon={<Radio className="h-4 w-4" />}>
                  Clip from live
                </Button>
              </Link>
            )
          }
        />
      )}

      <Modal
        open={preview !== null}
        onClose={() => setPreview(null)}
        title={preview?.title}
        description={preview ? `${preview.stream_title} · ${formatOffset(preview.start_offset)} · ${formatDuration(preview.duration)}` : undefined}
        width="max-w-4xl"
        footer={
          preview ? (
            <>
              <a href={fileUrl(preview.download_url)} download>
                <Button variant="secondary" icon={<Download className="h-4 w-4" />}>
                  Download MP4
                </Button>
              </a>
              <Link to={`/editor/${preview.clip_id}`}>
                <Button variant="primary" icon={<SlidersHorizontal className="h-4 w-4" />}>
                  Open editor
                </Button>
              </Link>
            </>
          ) : null
        }
      >
        {preview ? (
          <div className="space-y-3">
            {preview.rendered_video_url || preview.video_url ? (
              <video
                key={preview.id}
                src={fileUrl(preview.rendered_video_url || preview.video_url)}
                poster={preview.thumbnail_url ? fileUrl(preview.thumbnail_url) : undefined}
                controls
                playsInline
                preload="metadata"
                className="w-full rounded-xl border border-white/10 bg-black"
                {...playback}
              />
            ) : (
              <div className="flex aspect-video items-center justify-center rounded-xl border border-dashed border-white/10 bg-ink-950/60 text-sm text-zinc-500">
                The capture is still being prepared. This preview becomes available when processing completes.
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-500">
              <Badge tone={liveScoreTone(preview.viral_score)}>{formatScore(preview.viral_score)} viral score</Badge>
              {potentialLabel(preview.potential) ? (
                <Badge tone={potentialTone(preview.potential)}>{potentialLabel(preview.potential)}</Badge>
              ) : null}
              <Badge tone={LIVE_CLIP_STATUS[preview.status as keyof typeof LIVE_CLIP_STATUS]?.tone ?? "slate"}>
                {LIVE_CLIP_STATUS[preview.status as keyof typeof LIVE_CLIP_STATUS]?.label ?? preview.status}
              </Badge>
              {preview.rendered_video_url ? <Badge tone="emerald">Rendered</Badge> : null}
              <RenderStateBadge clip={preview} />
              <span className="inline-flex items-center gap-1">
                <ExternalLink className="h-3 w-3" />
                <a href={preview.source_url} target="_blank" rel="noreferrer" className="text-violet-300 hover:text-violet-200">
                  Source stream
                </a>
              </span>
            </div>
            {preview.reason ? <p className="text-xs leading-relaxed text-zinc-400">{preview.reason}</p> : null}
            {preview.render_error ? (
              <p className="rounded-lg border border-rose-500/20 bg-rose-500/[0.06] px-2 py-1.5 text-[11px] leading-relaxed text-rose-300">
                Render failed: {preview.render_error}
              </p>
            ) : null}
          </div>
        ) : null}
      </Modal>

      <Modal
        open={rename !== null}
        onClose={() => setRename(null)}
        title="Rename live clip"
        description="The hidden project and underlying clip are renamed too."
        footer={
          <>
            <Button variant="ghost" onClick={() => setRename(null)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              loading={renameClip.isPending}
              disabled={!renameTitle.trim()}
              onClick={() => rename && renameClip.mutate({ id: rename.id, title: renameTitle.trim() })}
            >
              Save name
            </Button>
          </>
        }
      >
        <Field label="Clip title">
          <Input
            value={renameTitle}
            maxLength={300}
            onChange={(event) => setRenameTitle(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && rename && renameTitle.trim()) {
                renameClip.mutate({ id: rename.id, title: renameTitle.trim() });
              }
            }}
          />
        </Field>
      </Modal>

      <Modal
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this live clip?"
        description="This removes the captured file, thumbnail, database row and its hidden project. It cannot be undone."
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              loading={deleteClip.isPending}
              onClick={() => deleting && deleteClip.mutate(deleting.id)}
            >
              Delete clip
            </Button>
          </>
        }
      >
        <p className="text-sm text-zinc-400">{deleting?.title}</p>
        <p className="mt-2 text-xs text-zinc-500">
          Published copies on YouTube or Instagram are not affected — remove those from the platform itself.
        </p>
      </Modal>

      {publishClip ? (
        <PublishDialog
          open
          clipId={publishClip.clip_id}
          onClose={() => setPublishClip(null)}
          onQueued={() => {
            void queryClient.invalidateQueries({ queryKey: ["publish-jobs"] });
            invalidate();
          }}
        />
      ) : null}
    </div>
  );
}
