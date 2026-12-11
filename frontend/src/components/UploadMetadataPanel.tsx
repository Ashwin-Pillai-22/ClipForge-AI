import { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, RefreshCw, Sparkles } from "lucide-react";
import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { relativeTime } from "../lib/format";
import type { Clip, MetadataKeywords, MetadataPlatform, UploadMetadata } from "../lib/types";
import { useToast } from "./Toasts";
import { Alert, Badge, Button, Card, Field, IconButton, Input, Select, Spinner, Textarea } from "./ui";

const PLATFORMS: Array<{ value: MetadataPlatform; label: string; hint: string }> = [
  {
    value: "youtube_shorts",
    label: "YouTube Shorts",
    hint: "Keyword-forward titles, a separate tag list and 3-5 hashtags.",
  },
  {
    value: "instagram_reels",
    label: "Instagram Reels",
    hint: "Conversational caption with 8-12 hashtags at the end.",
  },
  {
    value: "tiktok",
    label: "TikTok",
    hint: "Short native caption with 3-6 hashtags.",
  },
];

interface Draft {
  titles: string[];
  selectedTitle: number;
  description: string;
  tagsText: string;
  primary: string;
  secondary: string;
  longTail: string;
  hashtagsText: string;
}

function splitList(value: string): string[] {
  return value
    .split(/[,\n;]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function joinList(values: string[] | undefined): string {
  return (values ?? []).join(", ");
}

function readMetadata(clip: Clip): UploadMetadata | null {
  const raw = clip.upload_metadata_json;
  if (!raw || !Array.isArray(raw.titles) || typeof raw.description !== "string") return null;
  return {
    ...raw,
    titles: raw.titles,
    selected_title: raw.selected_title ?? 0,
    description: raw.description,
    tags: raw.tags ?? [],
    keywords: {
      primary: raw.keywords?.primary ?? [],
      secondary: raw.keywords?.secondary ?? [],
      long_tail: raw.keywords?.long_tail ?? [],
    },
    hashtags: raw.hashtags ?? [],
    platform: raw.platform ?? clip.metadata_platform ?? "youtube_shorts",
    model: raw.model ?? null,
    prompt_version: raw.prompt_version ?? "",
    fingerprint: raw.fingerprint ?? "",
    generated_at: raw.generated_at ?? clip.metadata_updated_at ?? new Date().toISOString(),
  } as UploadMetadata;
}

function toDraft(metadata: UploadMetadata): Draft {
  return {
    titles: metadata.titles.length ? metadata.titles : [""],
    selectedTitle: Math.min(metadata.selected_title ?? 0, Math.max(0, metadata.titles.length - 1)),
    description: metadata.description ?? "",
    tagsText: joinList(metadata.tags),
    primary: joinList(metadata.keywords?.primary),
    secondary: joinList(metadata.keywords?.secondary),
    longTail: joinList(metadata.keywords?.long_tail),
    hashtagsText: joinList(metadata.hashtags),
  };
}

function draftKey(draft: Draft): string {
  return JSON.stringify(draft);
}

function keywordsFrom(draft: Draft): MetadataKeywords {
  return {
    primary: splitList(draft.primary),
    secondary: splitList(draft.secondary),
    long_tail: splitList(draft.longTail),
  };
}

function payloadFrom(draft: Draft) {
  const titles = draft.titles.map((title) => title.trim()).filter(Boolean);
  return {
    titles,
    selected_title: Math.min(draft.selectedTitle, Math.max(0, titles.length - 1)),
    description: draft.description.trim(),
    tags: splitList(draft.tagsText),
    keywords: keywordsFrom(draft),
    hashtags: splitList(draft.hashtagsText),
  };
}

function copyAllText(draft: Draft): string {
  const title = (draft.titles[draft.selectedTitle] ?? draft.titles[0] ?? "").trim();
  const keywords = keywordsFrom(draft);
  return [
    `Title: ${title}`,
    "",
    "Description:",
    draft.description.trim(),
    "",
    `Tags: ${splitList(draft.tagsText).join(", ")}`,
    "",
    "Keywords:",
    `Primary: ${keywords.primary.join(", ")}`,
    `Secondary: ${keywords.secondary.join(", ")}`,
    `Long-tail: ${keywords.long_tail.join(", ")}`,
    "",
    `Hashtags: ${splitList(draft.hashtagsText).join(" ")}`,
  ]
    .join("\n")
    .trim();
}

function SectionHeading({
  title,
  hint,
  onCopy,
}: {
  title: string;
  hint: string;
  onCopy: () => void;
}) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div>
        <h3 className="font-display text-sm font-semibold text-white">{title}</h3>
        <p className="mt-0.5 text-[11px] leading-relaxed text-zinc-500">{hint}</p>
      </div>
      <Button size="sm" variant="ghost" icon={<Copy className="h-3.5 w-3.5" />} onClick={onCopy}>
        Copy
      </Button>
    </div>
  );
}

export function UploadMetadataPanel({ clip }: { clip: Clip }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const metadata = readMetadata(clip);
  const [draft, setDraft] = useState<Draft | null>(metadata ? toDraft(metadata) : null);
  const [baseline, setBaseline] = useState<string>(metadata ? draftKey(toDraft(metadata)) : "");
  const [platform, setPlatform] = useState<MetadataPlatform>(
    metadata?.platform ?? clip.metadata_platform ?? "youtube_shorts",
  );

  const stamp = clip.metadata_updated_at ?? "";

  useEffect(() => {
    const next = readMetadata(clip);
    if (!next) return;
    const nextDraft = toDraft(next);
    setDraft(nextDraft);
    setBaseline(draftKey(nextDraft));
    setPlatform(next.platform);
    // Only resync when the stored metadata changes, not on every poll tick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip.id, stamp]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["clip", clip.id] });
    void queryClient.invalidateQueries({ queryKey: ["clips"] });
  };

  const generate = useMutation({
    mutationFn: (payload: { force?: boolean; platform?: MetadataPlatform | null }) =>
      api.generateClipMetadata(clip.id, payload),
    onSuccess: (result) => {
      toast.success("Upload metadata", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not generate metadata", errorMessage(error)),
  });

  const save = useMutation({
    mutationFn: (payload: ReturnType<typeof payloadFrom>) => api.updateClipMetadata(clip.id, payload),
    onSuccess: (result) => {
      toast.success("Metadata saved", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Could not save metadata", errorMessage(error)),
  });

  const status = clip.metadata_status ?? "NONE";
  const generating = status === "GENERATING";
  const failed = status === "FAILED";
  const ready = status === "COMPLETED" && Boolean(metadata);
  const dirty = Boolean(draft && baseline && draftKey(draft) !== baseline);
  const platformMismatch = Boolean(metadata && platform !== metadata.platform);
  const platformHint = PLATFORMS.find((item) => item.value === platform)?.hint ?? "";

  const statusMeta = generating
    ? { label: "Generating", tone: "amber" as const }
    : failed
      ? { label: "Failed", tone: "rose" as const }
      : ready
        ? { label: "Ready", tone: "emerald" as const }
        : { label: "Not generated", tone: "slate" as const };

  const patchDraft = (partial: Partial<Draft>) => {
    setDraft((current) => (current ? { ...current, ...partial } : current));
  };

  const setTitle = (index: number, value: string) => {
    setDraft((current) =>
      current ? { ...current, titles: current.titles.map((title, i) => (i === index ? value : title)) } : current,
    );
  };

  const copy = async (label: string, text: string) => {
    if (!text.trim()) {
      toast.info(`Nothing to copy`, `The ${label.toLowerCase()} section is empty.`);
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`${label} copied`);
    } catch {
      toast.error("Could not copy", "Your browser blocked clipboard access.");
    }
  };

  const regenerate = () => {
    if (dirty && !window.confirm("Regenerating replaces your unsaved edits. Continue?")) return;
    generate.mutate({ force: true, platform });
  };

  const startGeneration = () => generate.mutate({ force: true, platform });

  const saveChanges = () => {
    if (!draft) return;
    if (!draft.titles.some((title) => title.trim())) {
      toast.error("Add a title", "Keep at least one title before saving.");
      return;
    }
    if (!draft.description.trim()) {
      toast.error("Add a description", "The description cannot be empty.");
      return;
    }
    save.mutate(payloadFrom(draft));
  };

  const discardChanges = () => {
    if (!metadata) return;
    setDraft(toDraft(metadata));
    setPlatform(metadata.platform);
  };

  const selectedTitle = useMemo(
    () => (draft ? (draft.titles[draft.selectedTitle] ?? draft.titles[0] ?? "") : ""),
    [draft],
  );

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] px-4 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-violet-500/15 text-violet-300">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <h2 className="font-display text-sm font-semibold text-white">Upload metadata</h2>
            <p className="text-[11px] text-zinc-500">Ready-to-paste titles, description, tags, keywords and hashtags.</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statusMeta.tone} dot>
            {statusMeta.label}
          </Badge>
          {draft ? (
            <Button
              size="sm"
              variant="secondary"
              icon={<Copy className="h-3.5 w-3.5" />}
              onClick={() => void copy("All metadata", copyAllText(draft))}
            >
              Copy all
            </Button>
          ) : null}
          <Button
            size="sm"
            variant={draft ? "ghost" : "primary"}
            icon={<RefreshCw className={generating ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"} />}
            loading={generate.isPending}
            disabled={generating || save.isPending}
            onClick={draft ? regenerate : startGeneration}
          >
            {draft ? "Regenerate" : "Generate metadata"}
          </Button>
        </div>
      </div>

      <div className="space-y-4 p-4">
        <div className="grid gap-3 md:grid-cols-[minmax(0,260px)_minmax(0,1fr)] md:items-start">
          <Field label="Target platform" hint={platformHint}>
            <Select
              value={platform}
              disabled={generating}
              onChange={(event) => setPlatform(event.target.value as MetadataPlatform)}
            >
              {PLATFORMS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </Select>
          </Field>
          <div className="space-y-2">
            {platformMismatch ? (
              <Alert tone="amber" title="Platform changed">
                Regenerate to rewrite the metadata for {PLATFORMS.find((item) => item.value === platform)?.label}.
              </Alert>
            ) : null}
            {generating ? (
              <Alert tone="amber" title="Writing upload metadata">
                <span className="inline-flex items-center gap-2">
                  <Spinner className="h-3.5 w-3.5" />
                  The video render is not blocked. This usually takes a few seconds.
                </span>
              </Alert>
            ) : null}
            {failed ? (
              <Alert tone="rose" title="Metadata generation failed">
                <div className="space-y-2">
                  <p>{clip.metadata_error ?? "The model did not return usable metadata."}</p>
                  <p className="text-[11px] text-zinc-400">
                    The rendered video is safe. Retry whenever you like — no re-render is needed.
                  </p>
                  <Button size="sm" variant="secondary" onClick={startGeneration} loading={generate.isPending}>
                    Retry generation
                  </Button>
                </div>
              </Alert>
            ) : null}
            {!draft && !generating && !failed ? (
              <Alert tone="slate" title="No metadata yet">
                Generate titles, a description, tags, keywords and hashtags from this clip's transcript.
              </Alert>
            ) : null}
            {ready && metadata?.generated_at ? (
              <p className="text-[11px] text-zinc-600">
                Generated {relativeTime(metadata.generated_at)}
                {metadata.model ? ` · ${metadata.model}` : ""}
              </p>
            ) : null}
          </div>
        </div>

        {draft ? (
          <>
            <section className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
              <SectionHeading
                title="Title suggestions"
                hint="Pick the preferred option with the radio button, then edit any title before copying."
                onCopy={() => void copy("Title", selectedTitle)}
              />
              <div className="space-y-2">
                {draft.titles.map((title, index) => (
                  <div key={index} className="flex items-center gap-2">
                    <input
                      type="radio"
                      name={`preferred-title-${clip.id}`}
                      checked={draft.selectedTitle === index}
                      onChange={() => patchDraft({ selectedTitle: index })}
                      aria-label={`Use title option ${index + 1}`}
                      className="h-4 w-4 shrink-0 accent-violet-500"
                    />
                    <Input
                      value={title}
                      maxLength={120}
                      onChange={(event) => setTitle(index, event.target.value)}
                      placeholder={`Title option ${index + 1}`}
                      className="flex-1"
                    />
                    <IconButton
                      label="Copy this title"
                      onClick={() => void copy("Title", title)}
                      className="h-9 w-9 shrink-0"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </IconButton>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-zinc-600">Selected title: {selectedTitle || "—"}</p>
            </section>

            <section className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
              <SectionHeading
                title="Description"
                hint="Includes context, a call to action where it fits, and hashtags at the end."
                onCopy={() => void copy("Description", draft.description)}
              />
              <Textarea
                value={draft.description}
                onChange={(event) => patchDraft({ description: event.target.value })}
                rows={6}
                maxLength={5000}
                className="min-h-[150px]"
              />
            </section>

            <div className="grid gap-4 lg:grid-cols-2">
              <section className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
                <SectionHeading
                  title="Tags"
                  hint="Plain video metadata tags. YouTube keeps these separate from hashtags."
                  onCopy={() => void copy("Tags", splitList(draft.tagsText).join(", "))}
                />
                <Textarea
                  value={draft.tagsText}
                  onChange={(event) => patchDraft({ tagsText: event.target.value })}
                  rows={4}
                  placeholder="comma or newline separated"
                />
              </section>

              <section className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
                <SectionHeading
                  title="Hashtags"
                  hint="Mix of broad, niche and topic tags. Never claims a tag is trending."
                  onCopy={() => void copy("Hashtags", splitList(draft.hashtagsText).join(" "))}
                />
                <Textarea
                  value={draft.hashtagsText}
                  onChange={(event) => patchDraft({ hashtagsText: event.target.value })}
                  rows={4}
                  placeholder="#Topic, #Niche"
                />
              </section>
            </div>

            <section className="space-y-3 rounded-xl border border-white/[0.06] bg-ink-900/40 p-3">
              <SectionHeading
                title="SEO keywords"
                hint="Primary, secondary and long-tail search phrases. Kept separate to avoid keyword stuffing."
                onCopy={() => {
                  const keywords = keywordsFrom(draft);
                  void copy(
                    "Keywords",
                    [
                      `Primary: ${keywords.primary.join(", ")}`,
                      `Secondary: ${keywords.secondary.join(", ")}`,
                      `Long-tail: ${keywords.long_tail.join(", ")}`,
                    ].join("\n"),
                  );
                }}
              />
              <div className="grid gap-3 md:grid-cols-3">
                <Field label="Primary">
                  <Textarea
                    value={draft.primary}
                    onChange={(event) => patchDraft({ primary: event.target.value })}
                    rows={3}
                    placeholder="core search term"
                  />
                </Field>
                <Field label="Secondary">
                  <Textarea
                    value={draft.secondary}
                    onChange={(event) => patchDraft({ secondary: event.target.value })}
                    rows={3}
                    placeholder="supporting term"
                  />
                </Field>
                <Field label="Long-tail">
                  <Textarea
                    value={draft.longTail}
                    onChange={(event) => patchDraft({ longTail: event.target.value })}
                    rows={3}
                    placeholder="natural search phrase"
                  />
                </Field>
              </div>
            </section>

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.07] pt-3">
              <p className="text-[10px] leading-relaxed text-zinc-600">
                {dirty ? "Unsaved edits. Copy uses your current text." : "All edits saved."}
              </p>
              <div className="flex gap-2">
                <Button size="sm" variant="ghost" onClick={discardChanges} disabled={!dirty || generating}>
                  Discard
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  icon={<Check className="h-3.5 w-3.5" />}
                  loading={save.isPending}
                  disabled={!dirty || generating}
                  onClick={saveChanges}
                >
                  Save metadata
                </Button>
              </div>
            </div>
          </>
        ) : null}
      </div>
    </Card>
  );
}
