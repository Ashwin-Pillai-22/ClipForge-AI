import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCheck,
  Clapperboard,
  Clock,
  Download,
  ExternalLink,
  Film,
  Play,
  Scissors,
  Search,
  Settings2,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  X,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { usePlaybackReporter } from "../lib/mediaPlayback";
import { cn, formatDuration, formatScore, formatTimecode, scoreTone, truncate } from "../lib/format";
import { potentialLabel, potentialTone } from "../lib/live";
import { useProject, useProjectClips, useProjects } from "../lib/queries";
import { ANIMATION_NAMES, ASPECT_LABELS, CAPTION_PRESET_NAMES, CLIP_CATEGORIES, MOOD_META, editingStatusMeta } from "../lib/status";
import type { Clip, ClipStatus, MomentDecision, Project } from "../lib/types";
import { ClipStatusBadge } from "../components/StatusBadges";
import { ProjectStatusBadge } from "../components/StatusBadges";
import { ScoreBreakdown } from "../components/ScoreBreakdown";
import { useToast } from "../components/Toasts";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Input,
  Modal,
  PageHeader,
  Select,
  Skeleton,
  Tabs,
  Textarea,
} from "../components/ui";

type Filter = "ALL" | "READY" | ClipStatus;
type SortKey = "score" | "duration" | "timeline";

const FILTERS: Array<{ value: Filter; label: string }> = [
  { value: "ALL", label: "All" },
  { value: "READY", label: "Approved" },
  { value: "SUGGESTED", label: "Suggested" },
  { value: "COMPLETED", label: "Rendered" },
  { value: "REJECTED", label: "Rejected" },
  { value: "FAILED", label: "Failed" },
];

function matchesFilter(clip: Clip, filter: Filter): boolean {
  if (filter === "ALL") return true;
  if (filter === "READY") return clip.status === "APPROVED" || clip.status === "RENDERING" || clip.status === "COMPLETED";
  return clip.status === filter;
}

function ScorePill({ score }: { score: number }) {
  return (
    <span
      className={cn(
        "inline-flex h-9 min-w-9 items-center justify-center rounded-lg border px-1.5 font-mono text-xs font-semibold",
        scoreTone(score) === "violet" && "border-violet-500/30 bg-violet-500/10 text-violet-200",
        scoreTone(score) === "emerald" && "border-emerald-500/30 bg-emerald-500/10 text-emerald-200",
        scoreTone(score) === "amber" && "border-amber-500/30 bg-amber-500/10 text-amber-200",
        scoreTone(score) === "rose" && "border-rose-500/30 bg-rose-500/10 text-rose-200",
      )}
      title="Composite editorial score"
    >
      {formatScore(score)}
    </span>
  );
}

function ClipRow({
  clip,
  index,
  selected,
  checked,
  onSelect,
  onCheck,
  onApprove,
  onReject,
  busy,
}: {
  clip: Clip;
  index: number;
  selected: boolean;
  checked: boolean;
  onSelect: () => void;
  onCheck: () => void;
  onApprove: () => void;
  onReject: () => void;
  busy: boolean;
}) {
  return (
    <div
      className={cn(
        "group relative rounded-xl border transition",
        selected
          ? "border-violet-500/40 bg-violet-500/[0.07]"
          : "border-white/[0.07] bg-ink-850/70 hover:border-white/15 hover:bg-ink-800/80",
      )}
    >
      <div className="flex items-start gap-3 p-3">
        <div className="flex flex-col items-center gap-2 pt-0.5">
          <button
            type="button"
            onClick={onCheck}
            aria-label={checked ? "Deselect clip" : "Select clip for batch actions"}
            className={cn(
              "flex h-4 w-4 items-center justify-center rounded border transition",
              checked ? "border-violet-400 bg-violet-500 text-white" : "border-white/20 bg-ink-900 hover:border-violet-400/60",
            )}
          >
            {checked ? <Check className="h-3 w-3" /> : null}
          </button>
          <span className="font-mono text-[10px] text-zinc-600">{String(index + 1).padStart(2, "0")}</span>
        </div>

        <button type="button" onClick={onSelect} className="relative h-14 w-24 shrink-0 overflow-hidden rounded-lg bg-ink-900">
          {clip.thumbnail_url ? (
            <img src={fileUrl(clip.thumbnail_url)} alt="" className="h-full w-full object-cover" loading="lazy" />
          ) : (
            <div className="flex h-full w-full items-center justify-center">
              <Film className="h-4 w-4 text-zinc-700" />
            </div>
          )}
          <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1 py-0.5 font-mono text-[9px] text-white/90">
            {formatDuration(clip.duration)}
          </span>
        </button>

        <button type="button" onClick={onSelect} className="min-w-0 flex-1 text-left">
          <div className="flex items-start justify-between gap-2">
            <h4 className={cn("truncate text-[13px] font-semibold", selected ? "text-white" : "text-zinc-200")}>
              {clip.title}
            </h4>
            <ScorePill score={clip.composite_score} />
          </div>
          {clip.hook ? <p className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-zinc-500">{clip.hook}</p> : null}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-zinc-600">
            <span className="font-mono">
              {formatTimecode(clip.start)} → {formatTimecode(clip.end)}
            </span>
            {clip.category ? <span className="rounded bg-white/[0.05] px-1.5 py-0.5 text-zinc-400">{clip.category}</span> : null}
            {potentialLabel(clip.potential) ? (
              <Badge tone={potentialTone(clip.potential)}>{potentialLabel(clip.potential)}</Badge>
            ) : null}
            <ClipStatusBadge status={clip.status} />
            <Badge tone={editingStatusMeta(clip.editing_status).tone} dot>
              {editingStatusMeta(clip.editing_status).label}
            </Badge>
          </div>
        </button>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-white/[0.05] px-3 py-2">
        <button
          type="button"
          onClick={onSelect}
          className="inline-flex items-center gap-1 text-[10px] font-medium text-zinc-500 transition hover:text-violet-300"
        >
          <Play className="h-3 w-3" /> Preview & scores
        </button>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onApprove}
            disabled={busy || clip.status === "RENDERING"}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[10px] font-medium transition disabled:opacity-40",
              clip.status === "APPROVED" || clip.status === "COMPLETED"
                ? "bg-violet-500/15 text-violet-200"
                : "text-zinc-400 hover:bg-violet-500/15 hover:text-violet-200",
            )}
          >
            <ThumbsUp className="h-3 w-3" /> Approve
          </button>
          <button
            type="button"
            onClick={onReject}
            disabled={busy || clip.status === "RENDERING"}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[10px] font-medium transition disabled:opacity-40",
              clip.status === "REJECTED" ? "bg-rose-500/15 text-rose-200" : "text-zinc-400 hover:bg-rose-500/15 hover:text-rose-200",
            )}
          >
            <ThumbsDown className="h-3 w-3" /> Reject
          </button>
        </div>
      </div>
    </div>
  );
}

function ClipDetail({
  clip,
  project,
  onApprove,
  onReject,
  onRender,
  onUpdate,
  busy,
}: {
  clip: Clip;
  project: Project;
  onApprove: () => void;
  onReject: () => void;
  onRender: () => void;
  onUpdate: (payload: { title: string; hook: string; start: number; end: number }) => Promise<void>;
  busy: boolean;
}) {
  const [previewOpen, setPreviewOpen] = useState(false);
  const playback = usePlaybackReporter(`review:${clip.id}`);
  const [editOpen, setEditOpen] = useState(false);
  const [title, setTitle] = useState(clip.title);
  const [hook, setHook] = useState(clip.hook ?? "");
  const [start, setStart] = useState(clip.start);
  const [end, setEnd] = useState(clip.end);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setTitle(clip.title);
    setHook(clip.hook ?? "");
    setStart(clip.start);
    setEnd(clip.end);
    setPreviewOpen(false);
    setError(null);
  }, [clip.id, clip.updated_at, clip.title, clip.hook, clip.start, clip.end]);

  const rendered = clip.status === "COMPLETED" && clip.video_url;
  const previewSrc = rendered ? fileUrl(clip.video_url) : fileUrl(clip.preview_url);

  const save = async () => {
    if (end - start < 2) {
      setError("Clips must be at least 2 seconds long.");
      return;
    }
    if (project.duration && end > project.duration + 0.25) {
      setError("The end time is past the end of the source video.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await onUpdate({ title: title.trim(), hook, start: Number(start.toFixed(3)), end: Number(end.toFixed(3)) });
      setEditOpen(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.07] px-4 py-3">
          <div className="flex items-center gap-2">
            <Clapperboard className="h-4 w-4 text-violet-300" />
            <span className="font-display text-sm font-semibold text-white">{rendered ? "Rendered clip" : "Source preview"}</span>
            <ClipStatusBadge status={clip.status} />
          </div>
          <div className="flex items-center gap-1.5">
            {rendered ? (
              <a href={fileUrl(clip.video_url)} download>
                <Button size="sm" variant="secondary" icon={<Download className="h-3.5 w-3.5" />}>
                  Download
                </Button>
              </a>
            ) : null}
            <Link to={`/editor/${clip.id}`}>
              <Button size="sm" variant="outline" icon={<Settings2 className="h-3.5 w-3.5" />}>
                Edit style
              </Button>
            </Link>
          </div>
        </div>

        {rendered || previewOpen ? (
          <div className="flex justify-center bg-black p-2">
            <video
              key={previewSrc}
              src={previewSrc}
              poster={clip.thumbnail_url ? fileUrl(clip.thumbnail_url) : undefined}
              controls
              playsInline
              preload="metadata"
              className="max-h-[520px] w-auto max-w-full rounded-lg bg-black"
              {...playback}
            />
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setPreviewOpen(true)}
            className="group relative flex aspect-video w-full items-center justify-center overflow-hidden bg-ink-900"
          >
            {clip.thumbnail_url ? (
              <img src={fileUrl(clip.thumbnail_url)} alt="" className="h-full w-full object-cover opacity-70 transition group-hover:opacity-90" />
            ) : (
              <div className="h-full w-full bg-[radial-gradient(circle_at_30%_20%,rgba(139,92,246,0.25),transparent_60%)]" />
            )}
            <span className="absolute flex h-14 w-14 items-center justify-center rounded-full border border-white/20 bg-black/50 backdrop-blur transition group-hover:scale-105 group-hover:bg-violet-600/80">
              <Play className="ml-0.5 h-6 w-6 text-white" />
            </span>
            <span className="absolute bottom-3 rounded-full bg-black/60 px-2.5 py-1 text-[10px] text-white/80 backdrop-blur">
              Build a fast source preview (FFmpeg, cached)
            </span>
          </button>
        )}

        <div className="grid grid-cols-2 gap-px bg-white/[0.06] sm:grid-cols-4">
          {[
            { label: "In / out", value: `${formatTimecode(clip.start)} → ${formatTimecode(clip.end)}` },
            { label: "Duration", value: formatDuration(clip.duration) },
            { label: "Output", value: clip.out_width && clip.out_height ? `${clip.out_width}×${clip.out_height}` : "not rendered" },
            { label: "File size", value: clip.file_size ? `${(clip.file_size / 1024 / 1024).toFixed(1)} MB` : "—" },
          ].map((item) => (
            <div key={item.label} className="bg-ink-850 px-3 py-2">
              <div className="text-[9px] font-semibold uppercase tracking-[0.14em] text-zinc-600">{item.label}</div>
              <div className="mt-0.5 truncate font-mono text-[11px] text-zinc-300">{item.value}</div>
            </div>
          ))}
        </div>
      </Card>

      <Card className="p-4">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="font-display text-base font-semibold leading-snug text-white">{clip.title}</h3>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
              <Badge tone={scoreTone(clip.composite_score)} dot>
                {formatScore(clip.composite_score)} / 100
              </Badge>
              {clip.category ? <Badge tone="slate">{clip.category}</Badge> : null}
              {potentialLabel(clip.potential) ? (
                <Badge tone={potentialTone(clip.potential)}>{potentialLabel(clip.potential)}</Badge>
              ) : null}
              <Badge tone="slate">{formatDuration(clip.duration)}</Badge>
            </div>
          </div>
          <Button size="sm" variant="ghost" icon={<Settings2 className="h-3.5 w-3.5" />} onClick={() => setEditOpen(true)}>
            Edit
          </Button>
        </div>

        {clip.hook ? (
          <div className="mt-3 rounded-xl border border-violet-500/15 bg-violet-500/[0.05] p-3">
            <div className="text-[9px] font-semibold uppercase tracking-[0.16em] text-violet-300/80">Opening hook</div>
            <p className="mt-1 text-[13px] leading-relaxed text-zinc-200">{clip.hook}</p>
          </div>
        ) : null}

        {clip.reason ? (
          <div className="mt-3">
            <div className="text-[9px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Why this was picked</div>
            <p className="mt-1 text-xs leading-relaxed text-zinc-400">{clip.reason}</p>
          </div>
        ) : null}

        {clip.description ? (
          <p className="mt-2 text-xs leading-relaxed text-zinc-500">{clip.description}</p>
        ) : null}

        {clip.transcript ? (
          <div className="mt-3 rounded-xl border border-white/[0.06] bg-ink-900/50 p-3">
            <div className="text-[9px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Clip transcript</div>
            <p className="mt-1 max-h-36 overflow-y-auto text-xs leading-relaxed text-zinc-400">{clip.transcript}</p>
          </div>
        ) : null}

        {clip.warnings_json?.length ? (
          <Alert tone="amber" title="Review notes" className="mt-3" icon={<AlertTriangle className="h-4 w-4" />}>
            <ul className="list-disc space-y-0.5 pl-4">
              {clip.warnings_json.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          </Alert>
        ) : null}

        {clip.render_error ? (
          <Alert tone="rose" title="Render failed" className="mt-3">
            {clip.render_error}
          </Alert>
        ) : null}

        <div className="mt-4 flex flex-wrap gap-2">
          <Button
            variant={clip.status === "APPROVED" || clip.status === "COMPLETED" ? "success" : "primary"}
            icon={<ThumbsUp className="h-4 w-4" />}
            onClick={onApprove}
            disabled={busy || clip.status === "RENDERING"}
            loading={busy}
          >
            {clip.status === "APPROVED" || clip.status === "COMPLETED" ? "Approved" : "Approve clip"}
          </Button>
          <Button
            variant="danger"
            icon={<ThumbsDown className="h-4 w-4" />}
            onClick={onReject}
            disabled={busy || clip.status === "RENDERING"}
          >
            Reject
          </Button>
          <Button
            variant="outline"
            icon={<Scissors className="h-4 w-4" />}
            onClick={onRender}
            disabled={busy || clip.status === "RENDERING"}
            loading={clip.status === "RENDERING"}
          >
            {rendered ? "Re-render" : "Render 9:16"}
          </Button>
          <Link to={`/editor/${clip.id}`} className="ml-auto">
            <Button variant="secondary" icon={<ExternalLink className="h-4 w-4" />}>
              Open editor
            </Button>
          </Link>
        </div>
      </Card>

      <Card className="p-4">
        <div className="mb-3 flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-violet-300" />
          <span className="font-display text-sm font-semibold text-white">Score breakdown</span>
        </div>
        <ScoreBreakdown
          scores={clip.scores_json}
          composite={clip.composite_score}
          decision={(clip.scores_json.decision as MomentDecision | undefined) ?? null}
        />
      </Card>

      <Card className="p-4">
        <div className="mb-2 text-[9px] font-semibold uppercase tracking-[0.16em] text-zinc-500">Caption style</div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-400">
          {clip.mood_json?.mood && MOOD_META[clip.mood_json.mood] ? (
            <Badge tone={MOOD_META[clip.mood_json.mood].tone} dot>
              {MOOD_META[clip.mood_json.mood].label}
            </Badge>
          ) : null}
          <Badge tone="slate">
            {CAPTION_PRESET_NAMES[clip.render_settings_json.caption_preset ?? "modern_podcast"] ?? "Modern podcast"}
          </Badge>
          <Badge tone="slate">{clip.render_settings_json.caption_position ?? "bottom"}</Badge>
          <Badge tone="slate">
            {clip.render_settings_json.caption_mode === "sentence" ? "sentence reveal" : "word reveal"}
          </Badge>
          <Badge tone="slate">
            {ANIMATION_NAMES[clip.render_settings_json.caption_animation ?? "auto"] ?? "Auto"} animation
          </Badge>
          <Badge tone="slate">{ASPECT_LABELS[clip.render_settings_json.aspect_ratio ?? "9:16"] ?? "Vertical 9:16"}</Badge>
          <Badge tone="slate">reframe {clip.render_settings_json.reframe_mode ?? "auto"}</Badge>
          <Badge tone="slate">{clip.render_settings_json.normalize_audio === false ? "raw audio" : "normalized"}</Badge>
          {clip.render_settings_json.music_track ? <Badge tone="violet">music: {clip.render_settings_json.music_track}</Badge> : null}
        </div>
      </Card>

      <Modal
        open={editOpen}
        onClose={() => setEditOpen(false)}
        title="Edit clip"
        description="Changes invalidate any existing render. Times are snapped to the source audio."
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditOpen(false)} disabled={saving}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void save()} loading={saving} icon={<Check className="h-4 w-4" />}>
              Save changes
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          {error ? <Alert tone="rose">{error}</Alert> : null}
          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-300" htmlFor="clip-title">
              Title
            </label>
            <Input id="clip-title" value={title} onChange={(event) => setTitle(event.target.value)} maxLength={300} />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-300" htmlFor="clip-hook">
              Hook line
            </label>
            <Textarea id="clip-hook" value={hook} onChange={(event) => setHook(event.target.value)} rows={2} maxLength={500} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300" htmlFor="clip-start">
                Start (seconds)
              </label>
              <Input
                id="clip-start"
                type="number"
                step="0.05"
                min={0}
                max={project.duration ?? undefined}
                value={start}
                onChange={(event) => setStart(Number(event.target.value))}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300" htmlFor="clip-end">
                End (seconds)
              </label>
              <Input
                id="clip-end"
                type="number"
                step="0.05"
                min={0}
                max={project.duration ?? undefined}
                value={end}
                onChange={(event) => setEnd(Number(event.target.value))}
              />
            </div>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {CLIP_CATEGORIES.slice(0, 4).map((category) => (
              <Badge key={category} tone="slate">
                {category}
              </Badge>
            ))}
            <span className="text-[10px] text-zinc-600">
              Clip length {Number.isFinite(end - start) ? (end - start).toFixed(1) : "0.0"}s
            </span>
          </div>
        </div>
      </Modal>
    </div>
  );
}

function ProjectStudio({ projectId }: { projectId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const project = useProject(projectId);
  const clips = useProjectClips(projectId);
  const [filter, setFilter] = useState<Filter>("ALL");
  const [sort, setSort] = useState<SortKey>("score");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["clips"] });
    void queryClient.invalidateQueries({ queryKey: ["project", projectId] });
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    void queryClient.invalidateQueries({ queryKey: ["exports"] });
  };

  const statusMutation = useMutation({
    mutationFn: ({ clipId, action }: { clipId: string; action: "approve" | "reject" }) =>
      action === "approve" ? api.approveClip(clipId) : api.rejectClip(clipId),
    onSuccess: (result) => {
      toast.success(result.message, result.clip.title);
      invalidate();
    },
    onError: (error) => toast.error("Could not update clip", errorMessage(error)),
  });

  const renderClip = useMutation({
    mutationFn: (clip: Clip) => api.renderClip(clip.id),
    onSuccess: (result) => {
      toast.success("Render queued", `${result.job.id.slice(0, 14)}… is next in the worker queue.`);
      invalidate();
    },
    onError: (error) => toast.error("Could not render clip", errorMessage(error)),
  });

  const updateClip = useMutation({
    mutationFn: ({ clipId, payload }: { clipId: string; payload: { title: string; hook: string; start: number; end: number } }) =>
      api.updateClip(clipId, payload),
    onSuccess: (result) => {
      toast.success("Clip updated", "Existing renders were invalidated.");
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ["clip", result.clip.id] });
    },
    onError: (error) => toast.error("Could not save clip", errorMessage(error)),
  });

  const batchApprove = useMutation({
    mutationFn: (ids: string[]) => Promise.all(ids.map((id) => api.approveClip(id))),
    onSuccess: (results) => {
      toast.success(`${results.length} clip${results.length === 1 ? "" : "s"} approved`, "Queue a render when you are ready.");
      setChecked(new Set());
      invalidate();
    },
    onError: (error) => toast.error("Could not approve selection", errorMessage(error)),
  });

  const renderApproved = useMutation({
    mutationFn: () => api.renderApproved(projectId, {}),
    onSuccess: (result) => {
      toast.success("Render queued", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not start render", errorMessage(error)),
  });

  const items = clips.data?.items ?? [];
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const list = items.filter((clip) => {
      if (!matchesFilter(clip, filter)) return false;
      if (!needle) return true;
      return `${clip.title} ${clip.hook ?? ""} ${clip.transcript ?? ""} ${clip.category ?? ""}`.toLowerCase().includes(needle);
    });
    return list.sort((a, b) => {
      if (sort === "duration") return b.duration - a.duration;
      if (sort === "timeline") return a.start - b.start;
      return b.composite_score - a.composite_score;
    });
  }, [items, filter, search, sort]);

  const selected = items.find((clip) => clip.id === selectedId) ?? null;

  useEffect(() => {
    if (selectedId && !items.some((clip) => clip.id === selectedId)) setSelectedId(null);
  }, [items, selectedId]);

  useEffect(() => {
    if (!selectedId && filtered.length) setSelectedId(filtered[0].id);
  }, [filtered, selectedId]);

  const counts = useMemo(
    () => ({
      all: items.length,
      approved: items.filter((clip) => clip.status === "APPROVED" || clip.status === "RENDERING" || clip.status === "COMPLETED").length,
      suggested: items.filter((clip) => clip.status === "SUGGESTED").length,
      rendered: items.filter((clip) => clip.status === "COMPLETED").length,
      rejected: items.filter((clip) => clip.status === "REJECTED").length,
    }),
    [items],
  );

  const toggleChecked = (id: string) => {
    setChecked((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const busy = statusMutation.isPending || renderClip.isPending || batchApprove.isPending || renderApproved.isPending;

  if (clips.isLoading || project.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-24 w-full" />
        <div className="grid gap-4 lg:grid-cols-[420px_minmax(0,1fr)]">
          <div className="space-y-3">
            <Skeleton className="h-28 w-full" />
            <Skeleton className="h-28 w-full" />
            <Skeleton className="h-28 w-full" />
          </div>
          <Skeleton className="h-[620px] w-full" />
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
          <Link to="/review">
            <Button variant="secondary">Back to projects</Button>
          </Link>
        }
      />
    );
  }

  return (
    <div className="space-y-5">
      <PageHeader
        eyebrow="Clip review studio"
        title={project.data.title}
        description="Approve the moments worth publishing, tighten boundaries, then render vertical clips. Scores are an editorial estimate — you own the final call."
        actions={
          <>
            <Link to={`/processing/${projectId}`}>
              <Button variant="ghost" icon={<ArrowLeft className="h-4 w-4" />}>
                Processing
              </Button>
            </Link>
            <Link to={`/exports?project=${projectId}`}>
              <Button variant="secondary" icon={<Film className="h-4 w-4" />}>
                Exports ({counts.rendered})
              </Button>
            </Link>
            <Button
              variant="primary"
              icon={<Scissors className="h-4 w-4" />}
              loading={renderApproved.isPending}
              disabled={counts.approved === 0 || busy}
              onClick={() => renderApproved.mutate()}
            >
              Render approved
            </Button>
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <ProjectStatusBadge status={project.data.status} />
          <Badge tone="slate">{counts.all} clips</Badge>
          <Badge tone="violet">{counts.approved} approved</Badge>
          <Badge tone="emerald">{counts.rendered} rendered</Badge>
          {counts.rejected ? <Badge tone="slate">{counts.rejected} rejected</Badge> : null}
          {project.data.duration ? <Badge tone="slate">source {formatDuration(project.data.duration)}</Badge> : null}
        </div>
      </PageHeader>

      {items.length === 0 ? (
        <EmptyState
          icon={<Sparkles className="h-5 w-5" />}
          title="No clips yet"
          description="The LLM has not produced clip suggestions for this project. Check the processing log or re-run analysis."
          action={
            <Link to={`/processing/${projectId}`}>
              <Button variant="primary">Open processing</Button>
            </Link>
          }
        />
      ) : (
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)]">
          <div className="space-y-3">
            <Card className="p-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative min-w-0 flex-1">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" />
                  <Input
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                    placeholder="Search clips, hooks, transcript…"
                    className="h-9 py-1.5 pl-8 text-xs"
                  />
                </div>
                <Select value={sort} onChange={(event) => setSort(event.target.value as SortKey)} className="h-9 w-32 py-1.5 text-xs">
                  <option value="score">Best score</option>
                  <option value="duration">Longest</option>
                  <option value="timeline">Timeline</option>
                </Select>
              </div>
              <div className="mt-2.5">
                <Tabs
                  tabs={FILTERS.map((entry) => ({
                    value: entry.value,
                    label: entry.label,
                    count:
                      entry.value === "ALL"
                        ? counts.all
                        : entry.value === "READY"
                          ? counts.approved
                          : entry.value === "SUGGESTED"
                            ? counts.suggested
                            : entry.value === "COMPLETED"
                              ? counts.rendered
                              : entry.value === "REJECTED"
                                ? counts.rejected
                                : undefined,
                  }))}
                  value={filter}
                  onChange={setFilter}
                />
              </div>
              {checked.size ? (
                <div className="mt-2.5 flex items-center justify-between gap-2 rounded-lg border border-violet-500/20 bg-violet-500/[0.06] px-2.5 py-2">
                  <span className="text-[11px] text-violet-200">{checked.size} selected</span>
                  <div className="flex items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="outline"
                      icon={<CheckCheck className="h-3 w-3" />}
                      loading={batchApprove.isPending}
                      onClick={() => batchApprove.mutate([...checked])}
                    >
                      Approve
                    </Button>
                    <Button size="sm" variant="ghost" icon={<X className="h-3 w-3" />} onClick={() => setChecked(new Set())}>
                      Clear
                    </Button>
                  </div>
                </div>
              ) : null}
            </Card>

            <div className="space-y-2.5 lg:max-h-[calc(100vh-260px)] lg:overflow-y-auto lg:pr-1">
              {filtered.map((clip, index) => (
                <ClipRow
                  key={clip.id}
                  clip={clip}
                  index={index}
                  selected={clip.id === selectedId}
                  checked={checked.has(clip.id)}
                  onSelect={() => setSelectedId(clip.id)}
                  onCheck={() => toggleChecked(clip.id)}
                  onApprove={() => statusMutation.mutate({ clipId: clip.id, action: "approve" })}
                  onReject={() => statusMutation.mutate({ clipId: clip.id, action: "reject" })}
                  busy={busy}
                />
              ))}
              {filtered.length === 0 ? (
                <div className="rounded-xl border border-dashed border-white/10 px-4 py-10 text-center text-xs text-zinc-500">
                  No clips match this filter.
                </div>
              ) : null}
            </div>
          </div>

          <div className="lg:sticky lg:top-20">
            {selected ? (
              <ClipDetail
                clip={selected}
                project={project.data}
                busy={busy}
                onApprove={() => statusMutation.mutate({ clipId: selected.id, action: "approve" })}
                onReject={() => statusMutation.mutate({ clipId: selected.id, action: "reject" })}
                onRender={() => renderClip.mutate(selected)}
                onUpdate={async (payload) => {
                  await updateClip.mutateAsync({ clipId: selected.id, payload });
                }}
              />
            ) : (
              <EmptyState
                icon={<Clock className="h-5 w-5" />}
                title="Select a clip"
                description="Pick a suggestion on the left to see its preview, transcript, scores and render controls."
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function ProjectPicker() {
  const projects = useProjects({ limit: 100 });
  const ready = (projects.data?.items ?? []).filter((project) => project.clip_count > 0);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Clip review studio"
        title="Choose a project"
        description="Open any analyzed project to review AI suggestions, approve the strongest moments and render vertical clips."
        actions={
          <Link to="/new">
            <Button variant="primary" icon={<Sparkles className="h-4 w-4" />}>
              New project
            </Button>
          </Link>
        }
      />

      {projects.isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          <Skeleton className="h-56 w-full" />
          <Skeleton className="h-56 w-full" />
          <Skeleton className="h-56 w-full" />
        </div>
      ) : ready.length === 0 ? (
        <EmptyState
          icon={<Scissors className="h-5 w-5" />}
          title="No analyzed projects yet"
          description="Upload footage and run analysis. When the LLM suggests clips, they will appear here for review."
          action={
            <Link to="/new">
              <Button variant="primary">Start a project</Button>
            </Link>
          }
        />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {ready.map((project) => (
            <Link key={project.id} to={`/review/${project.id}`}>
              <Card hover className="group overflow-hidden">
                <div className="relative aspect-video bg-ink-900">
                  {project.thumbnail_url ? (
                    <img
                      src={fileUrl(project.thumbnail_url)}
                      alt=""
                      className="h-full w-full object-cover opacity-80 transition group-hover:opacity-100"
                      loading="lazy"
                    />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center">
                      <Film className="h-7 w-7 text-zinc-700" />
                    </div>
                  )}
                  <div className="absolute inset-0 bg-gradient-to-t from-ink-950/90 via-transparent to-transparent" />
                  <div className="absolute bottom-2.5 left-3 flex items-center gap-1.5">
                    <Badge tone="violet">{project.clip_count} clips</Badge>
                    {project.rendered_count ? <Badge tone="emerald">{project.rendered_count} rendered</Badge> : null}
                  </div>
                </div>
                <div className="p-4">
                  <h3 className="truncate font-display text-sm font-semibold text-white group-hover:text-violet-200">{project.title}</h3>
                  <div className="mt-1 flex items-center gap-2 text-[11px] text-zinc-500">
                    <ProjectStatusBadge status={project.status} />
                    {project.duration ? <span>{formatDuration(project.duration)}</span> : null}
                    <span>{project.approved_count} approved</span>
                  </div>
                  <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">
                    {truncate(project.settings_json.prompt ?? "Open the studio to inspect hooks, scores and transcripts.", 100)}
                  </p>
                </div>
              </Card>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

export function ReviewPage() {
  const { projectId } = useParams<{ projectId: string }>();
  if (!projectId) return <ProjectPicker />;
  return <ProjectStudio projectId={projectId} />;
}
