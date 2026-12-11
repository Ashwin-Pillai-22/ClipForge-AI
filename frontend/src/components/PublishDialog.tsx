import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  ImagePlus,
  Instagram,
  Lock,
  Send,
  Trash2,
  Unplug,
  Youtube,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatBytes, formatDuration } from "../lib/format";
import { queryKeys, usePublishDefaults } from "../lib/queries";
import type {
  Account,
  InstagramMetadata,
  PublishDefaults,
  SocialPlatform,
  YouTubeMetadata,
} from "../lib/types";
import { useToast } from "./Toasts";
import {
  Alert,
  Badge,
  Button,
  Field,
  Input,
  Modal,
  Select,
  Skeleton,
  Textarea,
  Toggle,
} from "./ui";

const PLATFORMS: Array<{
  id: SocialPlatform;
  label: string;
  icon: typeof Youtube;
  accent: string;
}> = [
  { id: "youtube", label: "YouTube Shorts", icon: Youtube, accent: "text-red-400" },
  { id: "instagram", label: "Instagram Reels", icon: Instagram, accent: "text-pink-400" },
];

function splitTags(value: string): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const part of value.split(/[,\n;]+/)) {
    const tag = part.trim().replace(/^#+/, "").slice(0, 60);
    if (!tag) continue;
    const key = tag.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    tags.push(tag);
    if (tags.length >= 20) break;
  }
  return tags;
}

function splitHashtags(value: string): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const part of value.split(/[\s,;]+/)) {
    const raw = part.trim().replace(/^#+/, "").replace(/[^0-9A-Za-z_]/g, "");
    if (!raw) continue;
    const tag = `#${raw}`;
    if (seen.has(tag.toLowerCase())) continue;
    seen.add(tag.toLowerCase());
    tags.push(tag);
    if (tags.length >= 30) break;
  }
  return tags;
}

function splitMentions(value: string): string[] {
  const seen = new Set<string>();
  const mentions: string[] = [];
  for (const part of value.split(/[\s,;]+/)) {
    const raw = part.trim().replace(/^@+/, "").replace(/[^0-9A-Za-z._]/g, "");
    if (!raw) continue;
    const mention = `@${raw}`;
    if (seen.has(mention.toLowerCase())) continue;
    seen.add(mention.toLowerCase());
    mentions.push(mention);
    if (mentions.length >= 20) break;
  }
  return mentions;
}

function PlatformPicker({
  platform,
  selected,
  account,
  disabled,
  onToggle,
}: {
  platform: (typeof PLATFORMS)[number];
  selected: boolean;
  account: Account | undefined;
  disabled: boolean;
  onToggle: () => void;
}) {
  const Icon = platform.icon;
  return (
    <button
      type="button"
      onClick={onToggle}
      disabled={disabled}
      aria-pressed={selected}
      className={cn(
        "flex flex-1 items-start gap-3 rounded-xl border p-3 text-left transition",
        selected
          ? "border-violet-500/50 bg-violet-500/[0.08] shadow-[0_0_0_1px_rgba(139,92,246,0.25)]"
          : "border-white/[0.08] bg-ink-900/40 hover:border-white/20",
        disabled && "cursor-not-allowed opacity-50",
      )}
    >
      <span
        className={cn(
          "mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-white/10 bg-ink-900/80",
          platform.accent,
        )}
      >
        <Icon className="h-4.5 w-4.5" style={{ width: 18, height: 18 }} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5 text-xs font-semibold text-zinc-100">
          {platform.label}
          {selected ? <CheckCircle2 className="h-3.5 w-3.5 text-violet-300" /> : null}
        </span>
        {account?.connected ? (
          <span className="mt-0.5 block truncate text-[11px] text-zinc-500">
            {account.display_name || account.username || "Connected"}
          </span>
        ) : (
          <span className="mt-0.5 flex items-center gap-1 text-[11px] text-amber-300">
            <Unplug className="h-3 w-3" /> Connect an account
          </span>
        )}
      </span>
    </button>
  );
}

function CompatibilityNote({
  label,
  ok,
  errors,
  warnings,
}: {
  label: string;
  ok: boolean;
  errors: string[];
  warnings: string[];
}) {
  if (ok && warnings.length === 0) return null;
  return (
    <div
      className={cn(
        "rounded-lg border p-2.5 text-[11px] leading-relaxed",
        ok ? "border-amber-500/25 bg-amber-500/[0.06] text-amber-200" : "border-rose-500/25 bg-rose-500/[0.06] text-rose-200",
      )}
    >
      <div className="flex items-center gap-1.5 font-semibold">
        {ok ? <AlertTriangle className="h-3.5 w-3.5" /> : <AlertTriangle className="h-3.5 w-3.5" />}
        {label}
      </div>
      {errors.length ? (
        <ul className="mt-1 list-disc space-y-0.5 pl-4">
          {errors.map((error) => (
            <li key={error}>{error}</li>
          ))}
        </ul>
      ) : null}
      {warnings.length ? (
        <ul className="mt-1 list-disc space-y-0.5 pl-4 opacity-90">
          {warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function PublishDialog({
  open,
  clipId,
  onClose,
  onQueued,
}: {
  open: boolean;
  clipId: string;
  onClose: () => void;
  onQueued?: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const defaultsQuery = usePublishDefaults(clipId, open);
  const defaults = defaultsQuery.data;

  const [initialized, setInitialized] = useState<string | null>(null);
  const [platforms, setPlatforms] = useState<SocialPlatform[]>([]);
  const [youtube, setYoutube] = useState<YouTubeMetadata | null>(null);
  const [instagram, setInstagram] = useState<InstagramMetadata | null>(null);
  const [tagsText, setTagsText] = useState("");
  const [hashtagsText, setHashtagsText] = useState("");
  const [mentionsText, setMentionsText] = useState("");
  const [confirmPublic, setConfirmPublic] = useState(false);
  const [thumbBusy, setThumbBusy] = useState(false);

  const applyDefaults = (data: PublishDefaults) => {
    const connected = data.accounts.filter((account) => account.connected);
    const compatible = connected.filter((account) =>
      account.platform === "youtube" ? data.youtube_compatibility.ok : data.instagram_compatibility.ok,
    );
    setPlatforms(compatible.map((account) => account.platform));
    setYoutube(data.youtube);
    setInstagram(data.instagram);
    setTagsText(data.youtube.tags.join(", "));
    setHashtagsText(data.instagram.hashtags.join(" "));
    setMentionsText(data.instagram.mentions.join(" "));
    setConfirmPublic(false);
  };

  useEffect(() => {
    if (!open) {
      setInitialized(null);
      return;
    }
    if (defaults && initialized !== defaults.clip_id) {
      setInitialized(defaults.clip_id);
      applyDefaults(defaults);
    }
    // applyDefaults is intentionally only called when a new clip loads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, defaults, initialized]);

  const accountFor = (platform: SocialPlatform): Account | undefined =>
    defaults?.accounts.find((account) => account.platform === platform);

  const togglePlatform = (platform: SocialPlatform) => {
    setPlatforms((current) =>
      current.includes(platform) ? current.filter((item) => item !== platform) : [...current, platform],
    );
  };

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.publishDefaults(clipId) });
    void queryClient.invalidateQueries({ queryKey: ["publish-jobs"] });
  };

  const thumbnail = useMutation({
    mutationFn: (file: File) => api.uploadPublishThumbnail(clipId, file),
    onSuccess: (result) => {
      toast.success("Thumbnail saved", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not save the thumbnail", errorMessage(error)),
  });

  const removeThumbnail = useMutation({
    mutationFn: () => api.deletePublishThumbnail(clipId),
    onSuccess: (result) => {
      toast.info("Thumbnail removed", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not remove the thumbnail", errorMessage(error)),
  });

  const publish = useMutation({
    mutationFn: () =>
      api.publishClip(clipId, {
        platforms,
        youtube: platforms.includes("youtube") && youtube ? { ...youtube, tags: splitTags(tagsText) } : null,
        instagram:
          platforms.includes("instagram") && instagram
            ? {
                ...instagram,
                hashtags: splitHashtags(hashtagsText),
                mentions: splitMentions(mentionsText),
              }
            : null,
        confirm_public: confirmPublic,
      }),
    onSuccess: (result) => {
      const failed = result.items.filter((job) => job.status === "FAILED");
      const allPublished = result.items.length > 0 && result.items.every((job) => job.status === "PUBLISHED");
      if (failed.length) {
        toast.error("Publishing started with errors", failed[0].error ?? result.message);
      } else if (allPublished) {
        toast.info("Already published", result.message);
      } else {
        toast.success("Publishing started", result.message);
      }
      invalidate();
      onQueued?.();
      onClose();
    },
    onError: (error) => toast.error("Could not publish", errorMessage(error)),
  });

  const ytCompatibility = defaults?.youtube_compatibility;
  const igCompatibility = defaults?.instagram_compatibility;

  const selectedAccountsConnected = platforms.every((platform) => accountFor(platform)?.connected);
  const compatibilityOk = platforms.every((platform) =>
    platform === "youtube" ? ytCompatibility?.ok : igCompatibility?.ok,
  );
  const titleValid = Boolean(youtube && youtube.title.trim().length >= 1 && youtube.title.length <= 100);
  const captionValid = Boolean(instagram && instagram.caption.length <= 2200);
  const needsPublicConfirm = platforms.includes("youtube") && youtube?.privacy_status === "public";
  const publishedPlatforms = useMemo(
    () => new Set((defaults?.existing_jobs ?? []).filter((job) => job.status === "PUBLISHED").map((job) => job.platform)),
    [defaults],
  );

  const canPublish =
    platforms.length > 0 &&
    selectedAccountsConnected &&
    compatibilityOk &&
    (!platforms.includes("youtube") || titleValid) &&
    (!platforms.includes("instagram") || captionValid) &&
    (!needsPublicConfirm || confirmPublic) &&
    !publish.isPending;

  const handleThumbnailFile = (file: File | undefined) => {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      toast.error("Thumbnail too large", "YouTube thumbnails must be 2 MB or smaller.");
      return;
    }
    setThumbBusy(true);
    thumbnail.mutate(file, { onSettled: () => setThumbBusy(false) });
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Publish clip"
      description="Choose platforms, review the metadata each API receives, then confirm. Uploads run in the background."
      width="max-w-3xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            icon={<Send className="h-4 w-4" />}
            loading={publish.isPending}
            disabled={!canPublish}
            onClick={() => publish.mutate()}
          >
            Publish now
          </Button>
        </>
      }
    >
      {defaultsQuery.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-40 w-full" />
        </div>
      ) : defaultsQuery.isError ? (
        <Alert tone="rose" title="Could not load publish settings">
          {errorMessage(defaultsQuery.error)}
        </Alert>
      ) : !defaults ? null : (
        <div className="space-y-5">
          {/* Clip summary ------------------------------------------------- */}
          <div className="flex items-center gap-3 rounded-xl border border-white/[0.07] bg-ink-900/50 p-3">
            {defaults.thumbnail_url ? (
              <img
                src={fileUrl(defaults.thumbnail_url)}
                alt=""
                className="h-16 w-10 shrink-0 rounded-lg border border-white/10 object-cover"
              />
            ) : (
              <div className="h-16 w-10 shrink-0 rounded-lg border border-white/10 bg-ink-800" />
            )}
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-white">{defaults.clip_title}</div>
              <div className="mt-0.5 truncate text-[11px] text-zinc-500">{defaults.project_title}</div>
              <div className="mt-1 flex flex-wrap gap-1.5">
                <Badge tone="slate">{formatDuration(defaults.clip_duration)}</Badge>
                <Badge tone="slate">
                  {defaults.width && defaults.height ? `${defaults.width}×${defaults.height}` : "dimensions unknown"}
                </Badge>
                {defaults.size_bytes ? <Badge tone="slate">{formatBytes(defaults.size_bytes)}</Badge> : null}
              </div>
            </div>
          </div>

          {!defaults.rendered ? (
            <Alert tone="rose" title="Render this clip first">
              Publishing needs the finished MP4. Close this dialog, render the clip, then publish.
            </Alert>
          ) : null}

          {defaults.warnings.length ? (
            <Alert tone="amber" title="Before you publish">
              <ul className="list-disc space-y-1 pl-4">
                {defaults.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </Alert>
          ) : null}

          {publishedPlatforms.size ? (
            <Alert tone="emerald" title="Already published">
              This exact render is already live on{" "}
              {[...publishedPlatforms].map((platform) => (platform === "youtube" ? "YouTube" : "Instagram")).join(" and ")}.
              Re-selecting it will not upload a duplicate.{" "}
              {(defaults.existing_jobs ?? [])
                .filter((job) => job.status === "PUBLISHED" && job.remote_url)
                .map((job) => (
                  <a
                    key={job.id}
                    href={job.remote_url ?? "#"}
                    target="_blank"
                    rel="noreferrer"
                    className="mr-2 inline-flex items-center gap-0.5 underline"
                  >
                    {job.platform === "youtube" ? "YouTube" : "Instagram"} post
                    <ExternalLink className="h-3 w-3" />
                  </a>
                ))}
            </Alert>
          ) : null}

          {/* Platforms ---------------------------------------------------- */}
          <section>
            <div className="mb-2 flex items-center justify-between gap-2">
              <h4 className="text-xs font-semibold uppercase tracking-[0.14em] text-zinc-400">Platforms</h4>
              <Link to="/settings" className="text-[11px] text-violet-300 underline-offset-2 hover:underline">
                Manage accounts
              </Link>
            </div>
            <div className="flex flex-col gap-2 sm:flex-row">
              {PLATFORMS.map((platform) => (
                <PlatformPicker
                  key={platform.id}
                  platform={platform}
                  account={accountFor(platform.id)}
                  selected={platforms.includes(platform.id)}
                  disabled={!defaults.rendered}
                  onToggle={() => togglePlatform(platform.id)}
                />
              ))}
            </div>
            {platforms.length === 0 ? (
              <p className="mt-2 text-[11px] text-amber-300">
                Select at least one platform. If both are disabled, connect an account in Settings.
              </p>
            ) : null}
          </section>

          {/* YouTube ------------------------------------------------------ */}
          {platforms.includes("youtube") && youtube ? (
            <section className="rounded-xl border border-white/[0.07] bg-ink-900/30 p-3.5">
              <div className="mb-3 flex items-center gap-2">
                <Youtube className="h-4 w-4 text-red-400" />
                <h4 className="text-sm font-semibold text-white">YouTube metadata</h4>
                <Badge tone="slate">Shorts</Badge>
              </div>

              {ytCompatibility ? (
                <CompatibilityNote
                  label="YouTube compatibility"
                  ok={ytCompatibility.ok}
                  errors={ytCompatibility.errors}
                  warnings={ytCompatibility.warnings}
                />
              ) : null}
              {defaults.youtube.display_title ? (
                <p className="mt-2 text-[11px] text-zinc-500">
                  Generated display title:{" "}
                  <span className="text-zinc-300">{defaults.youtube.display_title}</span>
                </p>
              ) : null}

              <div className="mt-3 space-y-3">
                <Field
                  label={
                    <span className="flex items-center justify-between gap-2">
                      <span>Title</span>
                      <span className="font-mono text-[10px] text-zinc-500">{youtube.title.length}/100</span>
                    </span>
                  }
                  error={!titleValid ? "A title is required." : undefined}
                >
                  <Input
                    value={youtube.title}
                    maxLength={100}
                    onChange={(event) => setYoutube({ ...youtube, title: event.target.value })}
                    placeholder="A short, specific title"
                  />
                </Field>

                <Field
                  label={
                    <span className="flex items-center justify-between gap-2">
                      <span>Description</span>
                      <span className="font-mono text-[10px] text-zinc-500">{youtube.description.length}/5000</span>
                    </span>
                  }
                  hint="Hashtags in the description become clickable Shorts topics."
                >
                  <Textarea
                    value={youtube.description}
                    maxLength={5000}
                    rows={5}
                    onChange={(event) => setYoutube({ ...youtube, description: event.target.value })}
                  />
                </Field>

                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Tags" hint="Comma separated. YouTube caps tags at 500 characters.">
                    <Input value={tagsText} onChange={(event) => setTagsText(event.target.value)} placeholder="podcast, mindset, habits" />
                  </Field>
                  <Field label="Category">
                    <Select
                      value={youtube.category_id}
                      onChange={(event) => setYoutube({ ...youtube, category_id: event.target.value })}
                    >
                      {defaults.youtube_categories.map((category) => (
                        <option key={category.id} value={category.id}>
                          {category.label}
                        </option>
                      ))}
                    </Select>
                  </Field>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Visibility" hint="Public uploads need an explicit confirmation below.">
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
                  <Field label="Audience">
                    <Toggle
                      checked={youtube.made_for_kids}
                      onChange={(checked) => setYoutube({ ...youtube, made_for_kids: checked })}
                      label="Made for kids"
                      description="Required by YouTube for child-directed content."
                    />
                  </Field>
                </div>

                <div className="rounded-xl border border-white/[0.07] bg-ink-900/40 p-3">
                  <div className="flex items-start gap-3">
                    <div className="relative h-20 w-32 shrink-0 overflow-hidden rounded-lg border border-white/10 bg-ink-800">
                      {defaults.custom_thumbnail_url || defaults.thumbnail_url ? (
                        <img
                          src={fileUrl(defaults.custom_thumbnail_url ?? defaults.thumbnail_url)}
                          alt="YouTube thumbnail"
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <div className="flex h-full items-center justify-center text-[10px] text-zinc-600">No image</div>
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-medium text-zinc-200">Thumbnail</span>
                        {defaults.custom_thumbnail_url ? <Badge tone="violet">custom</Badge> : <Badge tone="slate">from clip</Badge>}
                      </div>
                      <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">
                        JPEG or PNG, up to 2 MB, 1280×720 recommended. Custom thumbnails may be ignored by YouTube for
                        unverified channels; the upload still succeeds.
                      </p>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-500/10 px-2.5 py-1.5 text-[11px] font-medium text-violet-300 transition hover:bg-violet-500/20">
                          <ImagePlus className="h-3.5 w-3.5" />
                          {thumbBusy || thumbnail.isPending ? "Uploading…" : "Upload image"}
                          <input
                            type="file"
                            accept="image/jpeg,image/png"
                            className="hidden"
                            disabled={thumbBusy || thumbnail.isPending}
                            onChange={(event) => {
                              handleThumbnailFile(event.target.files?.[0]);
                              event.target.value = "";
                            }}
                          />
                        </label>
                        {defaults.custom_thumbnail_url ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            icon={<Trash2 className="h-3.5 w-3.5" />}
                            loading={removeThumbnail.isPending}
                            onClick={() => removeThumbnail.mutate()}
                          >
                            Remove
                          </Button>
                        ) : null}
                        <label className="ml-auto flex items-center gap-2 text-[11px] text-zinc-400">
                          <input
                            type="checkbox"
                            checked={youtube.use_custom_thumbnail}
                            onChange={(event) => setYoutube({ ...youtube, use_custom_thumbnail: event.target.checked })}
                            className="h-3.5 w-3.5 rounded border-white/20 bg-ink-900"
                          />
                          Upload thumbnail
                        </label>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </section>
          ) : null}

          {/* Instagram ---------------------------------------------------- */}
          {platforms.includes("instagram") && instagram ? (
            <section className="rounded-xl border border-white/[0.07] bg-ink-900/30 p-3.5">
              <div className="mb-3 flex items-center gap-2">
                <Instagram className="h-4 w-4 text-pink-400" />
                <h4 className="text-sm font-semibold text-white">Instagram metadata</h4>
                <Badge tone="slate">Reels</Badge>
              </div>

              {igCompatibility ? (
                <CompatibilityNote
                  label="Instagram compatibility"
                  ok={igCompatibility.ok}
                  errors={igCompatibility.errors}
                  warnings={igCompatibility.warnings}
                />
              ) : null}
              {defaults.instagram.display_title ? (
                <p className="mt-2 text-[11px] text-zinc-500">
                  Generated display title:{" "}
                  <span className="text-zinc-300">{defaults.instagram.display_title}</span>{" "}
                  <span className="text-zinc-600">(not sent to Instagram; shown in history)</span>
                </p>
              ) : null}

              {!defaults.instagram_media_ready ? (
                <Alert tone="amber" className="mt-3" title="PUBLIC_BASE_URL is required">
                  Instagram downloads the MP4 from a public HTTPS URL. Set{" "}
                  <code className="rounded bg-black/40 px-1 text-[10px]">PUBLIC_BASE_URL</code> in{" "}
                  <code className="rounded bg-black/40 px-1 text-[10px]">backend/.env</code> and restart before publishing.
                </Alert>
              ) : null}

              <div className="mt-3 space-y-3">
                <Field
                  label={
                    <span className="flex items-center justify-between gap-2">
                      <span>Caption</span>
                      <span className="font-mono text-[10px] text-zinc-500">{instagram.caption.length}/2200</span>
                    </span>
                  }
                  hint="Instagram Reels have no separate title or tag fields. Hashtags and mentions are appended to this caption by the API."
                >
                  <Textarea
                    value={instagram.caption}
                    maxLength={2200}
                    rows={6}
                    onChange={(event) => setInstagram({ ...instagram, caption: event.target.value })}
                  />
                </Field>

                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Hashtags" hint="Space or comma separated. Added to the caption if missing.">
                    <Input value={hashtagsText} onChange={(event) => setHashtagsText(event.target.value)} placeholder="#podcast #mindset" />
                  </Field>
                  <Field label="Mentions" hint="Accounts to @mention, separated by spaces.">
                    <Input value={mentionsText} onChange={(event) => setMentionsText(event.target.value)} placeholder="@creator @brand" />
                  </Field>
                </div>

                <Toggle
                  checked={instagram.share_to_feed}
                  onChange={(checked) => setInstagram({ ...instagram, share_to_feed: checked })}
                  label="Also share to feed"
                  description="Shows the Reel in the main Instagram feed as well as the Reels tab."
                />
              </div>
            </section>
          ) : null}

          {/* Confirmation ------------------------------------------------- */}
          {needsPublicConfirm ? (
            <Alert tone="rose" title="This video will be public immediately">
              <label className="mt-1 flex cursor-pointer items-start gap-2 text-[12px]">
                <input
                  type="checkbox"
                  checked={confirmPublic}
                  onChange={(event) => setConfirmPublic(event.target.checked)}
                  className="mt-0.5 h-3.5 w-3.5 rounded border-white/20 bg-ink-900"
                />
                <span>I understand this upload is public and can be seen by anyone as soon as YouTube finishes processing.</span>
              </label>
            </Alert>
          ) : (
            <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
              <Lock className="h-3 w-3" />
              Uploads use the official platform APIs. A clip only shows as Published after the platform confirms it.
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
