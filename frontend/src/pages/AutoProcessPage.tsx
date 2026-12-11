import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Film,
  Instagram,
  ListChecks,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  XCircle,
  Youtube,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatDate, formatDuration, relativeTime, truncate } from "../lib/format";
import {
  AUTO_PROCESS_STEPS,
  CAPTION_ANIMATION_LABELS,
  PLATFORM_LABELS,
  joinList,
  splitList,
} from "../lib/autoProcess";
import { useAutoProcessRun, useAutoProcessRuns } from "../lib/queries";
import {
  AUTO_PROCESS_CHANNEL_STATUS,
  AUTO_PROCESS_CLIP_STATUS,
  AUTO_PROCESS_STATUS,
  ASPECT_LABELS,
  isAutoProcessActive,
} from "../lib/status";
import type {
  AutoProcessClip,
  AutoProcessConfig,
  AutoProcessRun,
  InstagramMetadata,
  SocialPlatform,
  YouTubeMetadata,
} from "../lib/types";
import { useToast } from "../components/Toasts";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Modal,
  PageHeader,
  ProgressBar,
  Select,
  Skeleton,
  Tabs,
  Textarea,
  Toggle,
} from "../components/ui";

const PLATFORM_ICON: Record<SocialPlatform, typeof Youtube> = {
  youtube: Youtube,
  instagram: Instagram,
};

function invalidateRunData(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: ["auto-process-run"] });
  void queryClient.invalidateQueries({ queryKey: ["auto-process-runs"] });
  void queryClient.invalidateQueries({ queryKey: ["auto-process-project"] });
  void queryClient.invalidateQueries({ queryKey: ["projects"] });
  void queryClient.invalidateQueries({ queryKey: ["project"] });
  void queryClient.invalidateQueries({ queryKey: ["clips"] });
}

function ChannelPill({ label, status }: { label: string; status: AutoProcessClip["caption_status"] }) {
  const meta = AUTO_PROCESS_CHANNEL_STATUS[status];
  return (
    <Badge tone={meta.tone} dot>
      <span className="text-[10px] uppercase tracking-wide opacity-70">{label}</span>
      {meta.label}
    </Badge>
  );
}

function Pipeline({ run }: { run: AutoProcessRun }) {
  const activeIndex = useMemo(() => {
    if (run.status === "COMPLETED") return AUTO_PROCESS_STEPS.length;
    if (run.status === "FAILED" || run.status === "CANCELLED") return -1;
    if (run.status === "ANALYZING") return 2;
    if (run.status === "WAITING_APPROVAL") return 7;
    const progress = run.progress;
    if (progress < 15) return 2;
    if (progress < 30) return 3;
    if (progress < 50) return 4;
    if (progress < 65) return 5;
    if (progress < 75) return 6;
    return 8;
  }, [run.progress, run.status]);

  return (
    <div className="flex gap-1.5 overflow-x-auto pb-1">
      {AUTO_PROCESS_STEPS.map((step, index) => {
        const done = activeIndex > index;
        const active = activeIndex === index;
        return (
          <div
            key={step.key}
            className={cn(
              "flex min-w-[82px] flex-1 flex-col gap-1 rounded-lg border px-2.5 py-2 text-center",
              done
                ? "border-emerald-500/20 bg-emerald-500/[0.06]"
                : active
                  ? "border-violet-500/40 bg-violet-500/10"
                  : "border-white/[0.06] bg-white/[0.015]",
            )}
          >
            <div className="flex items-center justify-center">
              {done ? (
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
              ) : active ? (
                <span className="h-2 w-2 animate-pulse rounded-full bg-violet-400" />
              ) : (
                <span className="h-2 w-2 rounded-full bg-white/15" />
              )}
            </div>
            <span
              className={cn(
                "text-[10px] font-medium leading-tight",
                done ? "text-emerald-300" : active ? "text-violet-200" : "text-zinc-500",
              )}
            >
              {step.label}
            </span>
          </div>
        );
      })}
    </div>
  );
}

function ClipMetadataSummary({ row }: { row: AutoProcessClip }) {
  const youtubeTitle = row.youtube_metadata.title;
  const instagramCaption = row.instagram_metadata.caption;
  if (!youtubeTitle && !instagramCaption) return null;
  return (
    <div className="mt-2 grid gap-1.5 rounded-lg border border-white/[0.06] bg-white/[0.015] p-2.5 text-[11px] text-zinc-400 sm:grid-cols-2">
      {youtubeTitle ? (
        <div className="min-w-0">
          <span className="text-[9px] font-semibold uppercase tracking-wide text-red-300/70">YouTube</span>
          <div className="truncate text-zinc-300">{youtubeTitle}</div>
        </div>
      ) : null}
      {instagramCaption ? (
        <div className="min-w-0">
          <span className="text-[9px] font-semibold uppercase tracking-wide text-pink-300/70">Instagram</span>
          <div className="truncate text-zinc-300">{instagramCaption}</div>
        </div>
      ) : null}
    </div>
  );
}

function ClipCard({
  row,
  config,
  retryPending,
  rerenderPending,
  approvePending,
  onRetry,
  onRerender,
  onEditMetadata,
  onApprove,
  onPublish,
}: {
  row: AutoProcessClip;
  config: AutoProcessConfig;
  retryPending: boolean;
  rerenderPending: boolean;
  approvePending: boolean;
  onRetry: () => void;
  onRerender: () => void;
  onEditMetadata: () => void;
  onApprove: () => void;
  onPublish: () => void;
}) {
  const meta = AUTO_PROCESS_CLIP_STATUS[row.status];
  const active = !["COMPLETED", "FAILED", "CANCELLED"].includes(row.status);

  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          {row.clip_thumbnail_url ? (
            <img
              src={fileUrl(row.clip_thumbnail_url)}
              alt=""
              className="h-20 w-12 shrink-0 rounded-lg border border-white/10 object-cover"
            />
          ) : (
            <div className="flex h-20 w-12 shrink-0 items-center justify-center rounded-lg border border-white/10 bg-ink-800">
              <Film className="h-4 w-4 text-white/25" />
            </div>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] font-mono text-zinc-600">#{row.position + 1}</span>
              <h3 className="line-clamp-2 text-sm font-semibold text-zinc-100">{row.clip_title}</h3>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5">
              <Badge tone={meta.tone} dot>
                {meta.label}
              </Badge>
              {row.clip_duration ? <Badge tone="slate">{formatDuration(row.clip_duration, "compact")}</Badge> : null}
              {row.attempts > 0 ? <Badge tone="slate">{row.attempts} attempt(s)</Badge> : null}
              {row.approved_at ? <Badge tone="emerald">Approved</Badge> : null}
            </div>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              <ChannelPill label="Captions" status={row.caption_status} />
              <ChannelPill label="Render" status={row.render_status} />
              <ChannelPill label="Metadata" status={row.metadata_status} />
              <ChannelPill label="YouTube" status={row.youtube_status} />
              <ChannelPill label="Instagram" status={row.instagram_status} />
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {row.clip_video_url ? (
            <a href={fileUrl(row.clip_video_url)} target="_blank" rel="noreferrer">
              <Button size="sm" variant="secondary" icon={<Play className="h-3.5 w-3.5" />}>
                Preview
              </Button>
            </a>
          ) : null}
          <Link to={`/editor/${row.clip_id}`}>
            <Button size="sm" variant="ghost" icon={<ExternalLink className="h-3.5 w-3.5" />}>
              Edit clip
            </Button>
          </Link>
          {row.can_approve ? (
            <Button
              size="sm"
              variant="success"
              loading={approvePending}
              onClick={onApprove}
              icon={<ShieldCheck className="h-3.5 w-3.5" />}
            >
              Approve
            </Button>
          ) : null}
          {row.can_publish ? (
            <Button size="sm" variant="primary" onClick={onPublish} icon={<Send className="h-3.5 w-3.5" />}>
              Publish
            </Button>
          ) : null}
          {row.can_retry ? (
            <Button
              size="sm"
              variant="secondary"
              loading={retryPending}
              onClick={onRetry}
              icon={<RotateCcw className="h-3.5 w-3.5" />}
            >
              Retry
            </Button>
          ) : null}
          {row.can_rerender ? (
            <Button
              size="sm"
              variant="ghost"
              loading={rerenderPending}
              onClick={onRerender}
              icon={<RefreshCw className="h-3.5 w-3.5" />}
            >
              Re-render
            </Button>
          ) : null}
          {row.can_edit_metadata ? (
            <Button size="sm" variant="ghost" onClick={onEditMetadata} icon={<Pencil className="h-3.5 w-3.5" />}>
              Metadata
            </Button>
          ) : null}
        </div>
      </div>

      {active ? (
        <div className="mt-3">
          <div className="mb-1 flex items-center justify-between gap-2 text-[10px] text-zinc-500">
            <span className="truncate">{row.message || meta.description}</span>
            <span className="shrink-0 font-mono text-violet-300">{Math.round(row.progress)}%</span>
          </div>
          <ProgressBar
            value={row.progress}
            height="h-1.5"
            tone={row.status === "WAITING_APPROVAL" ? "amber" : row.status === "PUBLISHING" ? "sky" : "violet"}
          />
        </div>
      ) : null}

      {row.error ? (
        <div className="mt-2 rounded-lg border border-rose-500/20 bg-rose-500/[0.05] p-2.5 text-[11px] leading-relaxed text-rose-200">
          <div className="flex items-start gap-1.5">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>
              {row.error}
              {row.hint ? <span className="mt-1 block text-rose-300/80">{row.hint}</span> : null}
            </span>
          </div>
          {row.error_code ? (
            <div className="mt-1 font-mono text-[9px] uppercase tracking-wide text-rose-300/60">{row.error_code}</div>
          ) : null}
        </div>
      ) : null}

      <ClipMetadataSummary row={row} />

      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-zinc-600">
        {row.published_at ? <span>Published {relativeTime(row.published_at)}</span> : null}
        {row.finished_at ? <span>Finished {relativeTime(row.finished_at)}</span> : null}
        <span>
          {ASPECT_LABELS[String(row.render_settings?.aspect_ratio ?? "9:16")] ?? "9:16"} ·{" "}
          {row.render_settings?.output_resolution ?? "1080p"}
          {row.render_settings?.captions_enabled === false ? " · no captions" : ""}
        </span>
        {config.caption.enabled ? <span>· {CAPTION_ANIMATION_LABELS[config.caption.animation]}</span> : null}
      </div>
    </Card>
  );
}

function MetadataModal({
  row,
  config,
  onClose,
  onSave,
  saving,
}: {
  row: AutoProcessClip;
  config: AutoProcessConfig;
  onClose: () => void;
  onSave: (payload: { youtube: YouTubeMetadata; instagram: InstagramMetadata }) => void;
  saving: boolean;
}) {
  const [tab, setTab] = useState<SocialPlatform>("youtube");
  const [youtube, setYoutube] = useState<YouTubeMetadata>({
    title: row.youtube_metadata.title ?? "",
    description: row.youtube_metadata.description ?? "",
    tags: row.youtube_metadata.tags ?? [],
    category_id: row.youtube_metadata.category_id ?? config.youtube.category_id,
    privacy_status: row.youtube_metadata.privacy_status ?? config.youtube.visibility,
    made_for_kids: row.youtube_metadata.made_for_kids ?? config.youtube.made_for_kids,
    use_custom_thumbnail: row.youtube_metadata.use_custom_thumbnail ?? config.youtube.use_custom_thumbnail,
  });
  const [instagram, setInstagram] = useState<InstagramMetadata>({
    caption: row.instagram_metadata.caption ?? "",
    hashtags: row.instagram_metadata.hashtags ?? [],
    mentions: row.instagram_metadata.mentions ?? [],
    share_to_feed: row.instagram_metadata.share_to_feed ?? config.instagram.share_to_feed,
  });

  const submit = () => {
    onSave({ youtube, instagram });
  };

  return (
    <Modal
      open
      onClose={onClose}
      title={`Metadata · ${row.clip_title}`}
      description="AI-generated copy from the clip content. Edit it before publishing; each platform keeps its own values."
      width="max-w-3xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} onClick={submit}>
            Save metadata
          </Button>
        </>
      }
    >
      <Tabs<SocialPlatform>
        value={tab}
        onChange={setTab}
        tabs={[
          { value: "youtube", label: "YouTube Shorts" },
          { value: "instagram", label: "Instagram Reels" },
        ]}
        className="mb-4"
      />

      {tab === "youtube" ? (
        <div className="space-y-4">
          <Field label="Title" hint="1–100 characters. Required by YouTube.">
            <Input
              value={youtube.title}
              onChange={(event) => setYoutube({ ...youtube, title: event.target.value.slice(0, 100) })}
              maxLength={100}
            />
          </Field>
          <Field label="Description">
            <Textarea
              value={youtube.description}
              onChange={(event) => setYoutube({ ...youtube, description: event.target.value.slice(0, 5000) })}
              maxLength={5000}
              className="min-h-[140px]"
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Tags" hint="Comma separated, up to 20.">
              <Input
                value={joinList(youtube.tags)}
                onChange={(event) => setYoutube({ ...youtube, tags: splitList(event.target.value) })}
              />
            </Field>
            <Field label="Category">
              <Select
                value={youtube.category_id}
                onChange={(event) => setYoutube({ ...youtube, category_id: event.target.value })}
              >
                <option value="1">Film & Animation</option>
                <option value="2">Autos & Vehicles</option>
                <option value="10">Music</option>
                <option value="15">Pets & Animals</option>
                <option value="17">Sports</option>
                <option value="19">Travel & Events</option>
                <option value="20">Gaming</option>
                <option value="22">People & Blogs</option>
                <option value="23">Comedy</option>
                <option value="24">Entertainment</option>
                <option value="25">News & Politics</option>
                <option value="26">Howto & Style</option>
                <option value="27">Education</option>
                <option value="28">Science & Technology</option>
                <option value="29">Nonprofits & Activism</option>
              </Select>
            </Field>
            <Field label="Visibility">
              <Select
                value={youtube.privacy_status}
                onChange={(event) =>
                  setYoutube({ ...youtube, privacy_status: event.target.value as YouTubeMetadata["privacy_status"] })
                }
              >
                <option value="private">Private</option>
                <option value="unlisted">Unlisted</option>
                <option value="public">Public</option>
              </Select>
            </Field>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Toggle
              checked={youtube.made_for_kids}
              onChange={(made_for_kids) => setYoutube({ ...youtube, made_for_kids })}
              label="Made for kids"
            />
            <Toggle
              checked={youtube.use_custom_thumbnail}
              onChange={(use_custom_thumbnail) => setYoutube({ ...youtube, use_custom_thumbnail })}
              label="Custom thumbnail"
              description="Best effort."
            />
          </div>
          {youtube.privacy_status === "public" && !config.publishing.confirm_public ? (
            <Alert tone="amber" title="Public upload needs confirmation">
              Set visibility to private/unlisted, or confirm public uploads when you publish this clip.
            </Alert>
          ) : null}
        </div>
      ) : (
        <div className="space-y-4">
          <Field label="Caption" hint="Up to 2,200 characters.">
            <Textarea
              value={instagram.caption}
              onChange={(event) => setInstagram({ ...instagram, caption: event.target.value.slice(0, 2200) })}
              maxLength={2200}
              className="min-h-[160px]"
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Hashtags" hint="Comma separated, up to 30.">
              <Input
                value={joinList(instagram.hashtags)}
                onChange={(event) => setInstagram({ ...instagram, hashtags: splitList(event.target.value) })}
              />
            </Field>
            <Field label="Mentions" hint="Optional @handles.">
              <Input
                value={joinList(instagram.mentions)}
                onChange={(event) => setInstagram({ ...instagram, mentions: splitList(event.target.value) })}
              />
            </Field>
          </div>
          <Toggle
            checked={instagram.share_to_feed}
            onChange={(share_to_feed) => setInstagram({ ...instagram, share_to_feed })}
            label="Also share to feed"
          />
        </div>
      )}
    </Modal>
  );
}

function PublishModal({
  row,
  config,
  onClose,
  onPublish,
  publishing,
}: {
  row: AutoProcessClip;
  config: AutoProcessConfig;
  onClose: () => void;
  onPublish: (platforms: SocialPlatform[], confirmPublic: boolean) => void;
  publishing: boolean;
}) {
  const enabled = useMemo(
    () =>
      (["youtube", "instagram"] as SocialPlatform[]).filter((platform) =>
        platform === "youtube" ? config.youtube.enabled : config.instagram.enabled,
      ),
    [config.instagram.enabled, config.youtube.enabled],
  );
  const alreadyPublished = (platform: SocialPlatform) =>
    (platform === "youtube" ? row.youtube_status : row.instagram_status) === "PUBLISHED";
  const [selected, setSelected] = useState<SocialPlatform[]>(
    enabled.filter((platform) => !alreadyPublished(platform)),
  );
  const [confirmPublic, setConfirmPublic] = useState(false);
  const needsPublic = selected.includes("youtube") && config.youtube.visibility === "public";

  const toggle = (platform: SocialPlatform) => {
    setSelected((current) =>
      current.includes(platform) ? current.filter((item) => item !== platform) : [...current, platform],
    );
  };

  return (
    <Modal
      open
      onClose={onClose}
      title={`Publish · ${row.clip_title}`}
      description="One rendered file, one publish job per platform. Reusing the same render never uploads it twice."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={publishing}>
            Cancel
          </Button>
          <Button
            variant="primary"
            loading={publishing}
            disabled={!selected.length || (needsPublic && !confirmPublic)}
            onClick={() => onPublish(selected, confirmPublic)}
            icon={<Send className="h-4 w-4" />}
          >
            Publish selected
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        {enabled.length === 0 ? (
          <Alert tone="amber" title="No platform is enabled">
            This run has both platforms disabled. Start a new run with a platform enabled to publish.
          </Alert>
        ) : null}
        {enabled.map((platform) => {
          const Icon = PLATFORM_ICON[platform];
          const published = alreadyPublished(platform);
          return (
            <label
              key={platform}
              className={cn(
                "flex cursor-pointer items-center gap-3 rounded-xl border p-3.5 transition",
                published
                  ? "cursor-not-allowed border-white/[0.06] bg-white/[0.015] opacity-60"
                  : selected.includes(platform)
                    ? "border-violet-500/40 bg-violet-500/[0.08]"
                    : "border-white/10 bg-ink-900/40 hover:border-white/20",
              )}
            >
              <input
                type="checkbox"
                className="h-4 w-4 accent-violet-500"
                checked={selected.includes(platform)}
                disabled={published}
                onChange={() => toggle(platform)}
              />
              <Icon className={platform === "youtube" ? "h-4 w-4 text-red-400" : "h-4 w-4 text-pink-400"} />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium text-zinc-200">{PLATFORM_LABELS[platform]}</span>
                <span className="block text-[11px] text-zinc-500">
                  {published
                    ? "Already published from this render."
                    : platform === "youtube"
                      ? `${config.youtube.visibility} · ${config.youtube.category_id} category`
                      : `${row.instagram_metadata.hashtags?.length ?? 0} hashtag(s) · share to feed ${
                          config.instagram.share_to_feed ? "on" : "off"
                        }`}
                </span>
              </span>
            </label>
          );
        })}

        {needsPublic ? (
          <div className="rounded-xl border border-amber-500/25 bg-amber-500/[0.06] p-3">
            <Toggle
              checked={confirmPublic}
              onChange={setConfirmPublic}
              label="I confirm this public upload"
              description="YouTube visibility is public. Confirm that you have the rights to publish this clip publicly."
            />
          </div>
        ) : null}

        {selected.includes("instagram") ? (
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-[11px] leading-relaxed text-zinc-500">
            Instagram fetches the render from the public signed media URL. Collaborators, location tags, trial Reels
            and scheduled publishing are not supported and will not be simulated.
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

function RunList() {
  const runsQuery = useAutoProcessRuns();
  const items = runsQuery.data?.items ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Auto process"
        title="Auto process & publish runs"
        description="Each run takes a source through clip generation, captions, rendering, metadata, validation and optional publishing. Clips are independent, so one failure never stops the rest."
        actions={
          <Link to="/new">
            <Button variant="primary" icon={<Sparkles className="h-4 w-4" />}>
              Start a run
            </Button>
          </Link>
        }
      />

      {runsQuery.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      ) : runsQuery.isError ? (
        <Alert tone="rose" title="Could not load runs">
          {errorMessage(runsQuery.error)}
        </Alert>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<ListChecks className="h-5 w-5" />}
          title="No auto process runs yet"
          description="Turn on Auto process & publish when creating a project to render, caption, write metadata and optionally publish the best clips in one pass."
          action={
            <Link to="/new">
              <Button variant="primary">Open new project</Button>
            </Link>
          }
        />
      ) : (
        <div className="space-y-3">
          {items.map((run) => {
            const meta = AUTO_PROCESS_STATUS[run.status];
            return (
              <Card key={run.id} hover className="p-4">
                <Link to={`/auto-process/${run.id}`} className="block">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="truncate text-sm font-semibold text-zinc-100">{run.project_title}</h3>
                        <Badge tone={meta.tone} dot>
                          {meta.label}
                        </Badge>
                        <Badge tone={run.config?.publishing?.mode === "publish" ? "amber" : "emerald"}>
                          {run.config?.publishing?.mode === "publish" ? "Publish" : "Save only"}
                        </Badge>
                      </div>
                      <p className="mt-1 text-[11px] text-zinc-500">{run.message || meta.description}</p>
                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        <Badge tone="emerald">{run.completed_clips} done</Badge>
                        <Badge tone="rose">{run.failed_clips} failed</Badge>
                        {run.summary?.waiting_approval ? (
                          <Badge tone="amber">{run.summary.waiting_approval} waiting approval</Badge>
                        ) : null}
                        <Badge tone="slate">{run.total_clips} clip(s)</Badge>
                      </div>
                    </div>
                    <div className="text-right text-[10px] text-zinc-600">
                      <div>{relativeTime(run.created_at)}</div>
                      <div className="mt-1 font-mono text-violet-300">{Math.round(run.progress)}%</div>
                    </div>
                  </div>
                  <div className="mt-3">
                    <ProgressBar value={run.progress} height="h-1.5" tone={meta.tone === "rose" ? "rose" : "violet"} />
                  </div>
                </Link>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}

function RunDashboard({ runId }: { runId: string }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const runQuery = useAutoProcessRun(runId);
  const run = runQuery.data;
  const [editing, setEditing] = useState<AutoProcessClip | null>(null);
  const [publishingRow, setPublishingRow] = useState<AutoProcessClip | null>(null);

  const done = () => invalidateRunData(queryClient);

  const retry = useMutation({
    mutationFn: (rowId: string) => api.retryAutoProcessClip(rowId),
    onSuccess: () => {
      toast.success("Retry queued", "The clip will resume from its last durable stage.");
      done();
    },
    onError: (error) => toast.error("Could not retry", errorMessage(error)),
  });

  const rerender = useMutation({
    mutationFn: (rowId: string) => api.rerenderAutoProcessClip(rowId),
    onSuccess: () => {
      toast.success("Re-render queued", "The clip will be rendered again with the run settings.");
      done();
    },
    onError: (error) => toast.error("Could not re-render", errorMessage(error)),
  });

  const approve = useMutation({
    mutationFn: (rowId: string) => api.approveAutoProcessClip(rowId),
    onSuccess: () => {
      toast.success("Approved", "Publishing will start on the next scheduler tick.");
      done();
    },
    onError: (error) => toast.error("Could not approve", errorMessage(error)),
  });

  const approveAll = useMutation({
    mutationFn: () => api.approveAllAutoProcessClips(runId),
    onSuccess: () => {
      toast.success("Approved all", "Every clip waiting for approval will publish.");
      done();
    },
    onError: (error) => toast.error("Could not approve clips", errorMessage(error)),
  });

  const cancel = useMutation({
    mutationFn: () => api.cancelAutoProcessRun(runId),
    onSuccess: () => {
      toast.info("Cancel requested", "Active renders and uploads are stopping.");
      done();
    },
    onError: (error) => toast.error("Could not cancel", errorMessage(error)),
  });

  const saveMetadata = useMutation({
    mutationFn: ({ rowId, youtube, instagram }: { rowId: string; youtube: YouTubeMetadata; instagram: InstagramMetadata }) =>
      api.updateAutoProcessClipMetadata(rowId, { youtube, instagram }),
    onSuccess: () => {
      toast.success("Metadata saved", "The updated copy will be used for the next publish attempt.");
      setEditing(null);
      done();
    },
    onError: (error) => toast.error("Could not save metadata", errorMessage(error)),
  });

  const publish = useMutation({
    mutationFn: ({
      rowId,
      platforms,
      confirmPublic,
    }: {
      rowId: string;
      platforms: SocialPlatform[];
      confirmPublic: boolean;
    }) => api.publishAutoProcessClip(rowId, { platforms, confirm_public: confirmPublic }),
    onSuccess: () => {
      toast.success("Publish queued", "Uploads are idempotent; retries never duplicate a published video.");
      setPublishingRow(null);
      done();
    },
    onError: (error) => toast.error("Could not publish", errorMessage(error)),
  });

  if (runQuery.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-32 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (runQuery.isError || !run) {
    return (
      <EmptyState
        icon={<AlertTriangle className="h-5 w-5" />}
        title="Auto process run not found"
        description={errorMessage(runQuery.error)}
        action={
          <Link to="/auto-process">
            <Button variant="secondary">Back to runs</Button>
          </Link>
        }
      />
    );
  }

  const meta = AUTO_PROCESS_STATUS[run.status];
  const active = isAutoProcessActive(run.status);
  const waiting = run.summary?.waiting_approval ?? run.clips.filter((row) => row.can_approve).length;
  const config = run.config;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Auto process & publish"
        title={run.project_title}
        description={run.message || meta.description}
        actions={
          <>
            {waiting > 0 ? (
              <Button
                variant="success"
                loading={approveAll.isPending}
                onClick={() => approveAll.mutate()}
                icon={<ShieldCheck className="h-4 w-4" />}
              >
                Approve all ({waiting})
              </Button>
            ) : null}
            {active ? (
              <Button
                variant="danger"
                loading={cancel.isPending}
                disabled={run.cancel_requested}
                onClick={() => {
                  if (window.confirm("Cancel this auto process run? Active renders and uploads will stop.")) {
                    cancel.mutate();
                  }
                }}
              >
                {run.cancel_requested ? "Cancelling…" : "Cancel run"}
              </Button>
            ) : null}
            <Link to={`/review/${run.project_id}`}>
              <Button variant="secondary" icon={<Film className="h-4 w-4" />}>
                Clip studio
              </Button>
            </Link>
            <Link to="/auto-process">
              <Button variant="ghost">All runs</Button>
            </Link>
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={meta.tone} dot>
            {meta.label}
          </Badge>
          <Badge tone={config?.publishing?.mode === "publish" ? "amber" : "emerald"}>
            {config?.publishing?.mode === "publish" ? "Publishing" : "Save only"}
          </Badge>
          {config?.publishing?.require_approval && config?.publishing?.mode === "publish" ? (
            <Badge tone="amber">Approval required</Badge>
          ) : null}
          <Badge tone="emerald">{run.completed_clips} completed</Badge>
          <Badge tone="rose">{run.failed_clips} failed</Badge>
          <Badge tone="slate">{run.total_clips} total</Badge>
          {run.started_at ? <span className="text-[10px] text-zinc-600">Started {relativeTime(run.started_at)}</span> : null}
        </div>
      </PageHeader>

      <Card className="p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-white">
            <ListChecks className="h-4 w-4 text-violet-300" />
            Pipeline
          </div>
          <div className="flex items-center gap-2 text-[10px] text-zinc-500">
            <Clock className="h-3 w-3" />
            {run.status === "ANALYZING" ? "Clip generation in progress" : run.message}
          </div>
        </div>
        <Pipeline run={run} />
        <div className="mt-3 flex items-center gap-3">
          <ProgressBar
            value={run.progress}
            height="h-2"
            tone={run.status === "FAILED" ? "rose" : run.status === "COMPLETED" ? "emerald" : "violet"}
          />
          <span className="shrink-0 font-mono text-xs text-violet-300">{Math.round(run.progress)}%</span>
        </div>
        <div className="mt-3 grid gap-2 text-[11px] text-zinc-500 sm:grid-cols-3">
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.015] px-3 py-2">
            <div className="text-[9px] uppercase tracking-wide text-zinc-600">Captions</div>
            <div className="mt-0.5 text-zinc-300">
              {config?.caption?.enabled ? CAPTION_ANIMATION_LABELS[config.caption.animation] : "Disabled"}
              {config?.caption?.enabled ? ` · ${config.caption.position}` : ""}
            </div>
          </div>
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.015] px-3 py-2">
            <div className="text-[9px] uppercase tracking-wide text-zinc-600">Render</div>
            <div className="mt-0.5 text-zinc-300">
              {config?.render?.resolution ?? "1080p"} · CRF {config?.render?.quality ?? 18} ·{" "}
              {config?.render?.aspect_ratio
                ? ASPECT_LABELS[config.render.aspect_ratio]
                : "clip aspect preserved"}
            </div>
          </div>
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.015] px-3 py-2">
            <div className="text-[9px] uppercase tracking-wide text-zinc-600">Targets</div>
            <div className="mt-0.5 text-zinc-300">
              {[
                config?.youtube?.enabled ? "YouTube Shorts" : null,
                config?.instagram?.enabled ? "Instagram Reels" : null,
              ]
                .filter(Boolean)
                .join(" + ") || "None"}
            </div>
          </div>
        </div>
      </Card>

      {run.error ? (
        <Alert tone="rose" title="Run failed">
          {run.error}
          {run.hint ? <div className="mt-1 text-rose-300/80">{run.hint}</div> : null}
        </Alert>
      ) : null}

      {run.status === "ANALYZING" && run.clips.length === 0 ? (
        <Card className="p-6 text-center">
          <Sparkles className="mx-auto h-6 w-6 text-violet-300" />
          <h3 className="mt-2 font-display text-sm font-semibold text-white">Generating clips from the source</h3>
          <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-zinc-500">
            Transcription and highlight detection run locally. As soon as clips are ranked, this dashboard snapshots
            them and starts captions, rendering and metadata automatically.
          </p>
          <div className="mx-auto mt-4 max-w-sm">
            <ProgressBar value={run.progress} tone="violet" />
          </div>
        </Card>
      ) : null}

      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-display text-sm font-semibold text-white">Clips</h2>
          <span className="text-[11px] text-zinc-500">
            {run.clips.length} clip(s) · updated {relativeTime(run.updated_at)}
          </span>
        </div>
        {run.clips.length === 0 ? (
          <EmptyState
            icon={<Film className="h-5 w-5" />}
            title="No clips snapshotted yet"
            description="This run is still analyzing the source. Clips appear here as soon as analysis finishes."
          />
        ) : (
          run.clips.map((row) => (
            <ClipCard
              key={row.id}
              row={row}
              config={config}
              retryPending={retry.isPending && retry.variables === row.id}
              rerenderPending={rerender.isPending && rerender.variables === row.id}
              approvePending={approve.isPending && approve.variables === row.id}
              onRetry={() => retry.mutate(row.id)}
              onRerender={() => rerender.mutate(row.id)}
              onApprove={() => approve.mutate(row.id)}
              onEditMetadata={() => setEditing(row)}
              onPublish={() => setPublishingRow(row)}
            />
          ))
        )}
      </div>

      {run.status === "COMPLETED" || run.status === "FAILED" || run.status === "CANCELLED" ? (
        <Card className="p-4">
          <div className="mb-3 flex items-center gap-2">
            {run.status === "COMPLETED" ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : run.status === "FAILED" ? (
              <XCircle className="h-4 w-4 text-rose-400" />
            ) : (
              <Clock className="h-4 w-4 text-zinc-400" />
            )}
            <h2 className="font-display text-sm font-semibold text-white">Summary</h2>
            <span className="ml-auto text-[10px] text-zinc-600">
              {run.finished_at ? `Finished ${formatDate(run.finished_at)}` : ""}
            </span>
          </div>
          <div className="grid gap-2 text-xs sm:grid-cols-4">
            {[
              { label: "Completed", value: run.summary?.completed ?? 0, tone: "emerald" as const },
              { label: "Failed", value: run.summary?.failed ?? 0, tone: "rose" as const },
              { label: "YouTube published", value: run.summary?.youtube_published ?? 0, tone: "sky" as const },
              { label: "Instagram published", value: run.summary?.instagram_published ?? 0, tone: "violet" as const },
            ].map((item) => (
              <div key={item.label} className="rounded-xl border border-white/[0.06] bg-white/[0.015] p-3">
                <div className="text-[9px] uppercase tracking-wide text-zinc-600">{item.label}</div>
                <div className="mt-1 font-display text-lg font-semibold text-white">{item.value}</div>
              </div>
            ))}
          </div>
          {run.summary?.errors?.length ? (
            <div className="mt-3 space-y-1.5">
              {run.summary.errors.map((error) => (
                <div
                  key={error.clip_id}
                  className="rounded-lg border border-rose-500/20 bg-rose-500/[0.05] px-3 py-2 text-[11px] text-rose-200"
                >
                  <span className="font-mono text-[9px] text-rose-300/60">{truncate(error.clip_id, 18)}</span>
                  <span className="ml-2">{error.message}</span>
                </div>
              ))}
            </div>
          ) : null}
          <div className="mt-3 flex flex-wrap gap-2">
            <Link to="/exports">
              <Button size="sm" variant="secondary" icon={<Film className="h-3.5 w-3.5" />}>
                Open exports
              </Button>
            </Link>
            <Link to="/publishing">
              <Button size="sm" variant="ghost" icon={<Send className="h-3.5 w-3.5" />}>
                Publishing history
              </Button>
            </Link>
          </div>
        </Card>
      ) : null}

      {editing ? (
        <MetadataModal
          key={editing.id}
          row={editing}
          config={config}
          saving={saveMetadata.isPending}
          onClose={() => setEditing(null)}
          onSave={({ youtube, instagram }) => {
            if (!youtube.title.trim()) {
              toast.error("YouTube title required", "Add a title before saving the YouTube metadata.");
              return;
            }
            saveMetadata.mutate({ rowId: editing.id, youtube, instagram });
          }}
        />
      ) : null}

      {publishingRow ? (
        <PublishModal
          key={publishingRow.id}
          row={publishingRow}
          config={config}
          publishing={publish.isPending}
          onClose={() => setPublishingRow(null)}
          onPublish={(platforms, confirmPublic) =>
            publish.mutate({ rowId: publishingRow.id, platforms, confirmPublic })
          }
        />
      ) : null}
    </div>
  );
}

export function AutoProcessPage() {
  const { runId } = useParams<{ runId: string }>();
  return runId ? <RunDashboard runId={runId} /> : <RunList />;
}
