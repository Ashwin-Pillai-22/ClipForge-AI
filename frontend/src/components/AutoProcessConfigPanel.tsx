import { Link } from "react-router-dom";
import {
  Captions,
  CheckCircle2,
  Film,
  Instagram,
  Music2,
  Send,
  Settings2,
  ShieldCheck,
  Type,
  Youtube,
} from "lucide-react";
import {
  CAPTION_ANIMATION_LABELS,
  CAPTION_ANIMATION_OPTIONS,
  CAPTION_BACKGROUND_LABELS,
  CAPTION_BACKGROUND_OPTIONS,
  CAPTION_POSITION_OPTIONS,
  YOUTUBE_CATEGORIES,
  describePublishing,
  joinList,
  splitList,
} from "../lib/autoProcess";
import { useAccounts, useMusic } from "../lib/queries";
import { ASPECT_LABELS } from "../lib/status";
import type { Account, AutoProcessConfig, AspectRatio, SocialPlatform } from "../lib/types";
import {
  Alert,
  Badge,
  Card,
  Field,
  Input,
  SegmentedControl,
  Select,
  Slider,
  Textarea,
  Toggle,
} from "./ui";

interface AutoProcessConfigPanelProps {
  value: AutoProcessConfig;
  onChange: (next: AutoProcessConfig) => void;
  disabled?: boolean;
}

function ColorField({
  label,
  value,
  onChange,
  disabled,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  return (
    <Field label={label}>
      <div className="flex items-center gap-2">
        <input
          type="color"
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value.toUpperCase())}
          className="h-9 w-10 shrink-0 cursor-pointer rounded-lg border border-white/10 bg-ink-900 p-1 disabled:cursor-not-allowed disabled:opacity-50"
          aria-label={`${label} colour`}
        />
        <Input
          value={value}
          disabled={disabled}
          onChange={(event) => {
            const next = event.target.value.toUpperCase();
            if (/^#[0-9A-F]{0,6}$/.test(next)) onChange(next);
          }}
          className="font-mono text-xs"
          maxLength={7}
        />
      </div>
    </Field>
  );
}

function CaptionPreview({ config }: { config: AutoProcessConfig }) {
  const caption = config.caption;
  const fontSize = Math.max(9, Math.round(caption.size * 0.2));
  const background =
    caption.background === "none"
      ? "transparent"
      : caption.background === "solid"
        ? caption.background_color
        : `${caption.background_color}99`;
  const outline = caption.outline
    ? `1px 1px 0 ${caption.outline_color}, -1px -1px 0 ${caption.outline_color}, 1px -1px 0 ${caption.outline_color}, -1px 1px 0 ${caption.outline_color}`
    : caption.shadow
      ? "0 2px 8px rgba(0,0,0,0.85)"
      : "none";
  const alignment =
    caption.position === "top" ? "items-start pt-4" : caption.position === "middle" ? "items-center" : "items-end pb-4";

  return (
    <div className="space-y-2">
      <div className="relative mx-auto flex aspect-[9/16] w-full max-w-[180px] overflow-hidden rounded-xl border border-white/10 bg-gradient-to-b from-ink-600 via-ink-700 to-ink-900 p-2.5">
        <div className="pointer-events-none absolute inset-x-0 top-1/3 h-px bg-white/10" aria-hidden />
        <div className="pointer-events-none absolute left-1/2 top-0 h-full w-px bg-white/[0.06]" aria-hidden />
        <div className={`relative flex h-full w-full flex-col ${alignment}`}>
          <span
            className="max-w-full rounded px-1.5 py-0.5 text-center font-semibold leading-snug"
            style={{
              background,
              color: caption.text_color,
              fontSize,
              textShadow: outline,
              textTransform: caption.uppercase ? "uppercase" : "none",
            }}
          >
            This is <span style={{ color: caption.highlight_color }}>your</span> caption
          </span>
        </div>
        <span className="absolute right-1.5 top-1.5 rounded bg-black/50 px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide text-white/70">
          Preview
        </span>
      </div>
      <div className="text-center text-[10px] text-zinc-500">
        {caption.enabled ? CAPTION_ANIMATION_LABELS[caption.animation] : "Captions disabled"} ·{" "}
        {CAPTION_BACKGROUND_LABELS[caption.background]}
      </div>
    </div>
  );
}

function ConnectedAccount({
  platform,
  accounts,
}: {
  platform: SocialPlatform;
  accounts: Account[];
}) {
  const account = accounts.find((item) => item.platform === platform && item.connected);
  return (
    <Field
      label="Account"
      hint={
        account
          ? "ClipForge uses the connected account for this platform."
          : `No connected ${platform === "youtube" ? "YouTube" : "Instagram"} account yet.`
      }
    >
      <div className="flex items-center gap-2 rounded-xl border border-white/10 bg-ink-900/80 px-3.5 py-2.5 text-sm">
        <span
          className={
            account
              ? "h-2 w-2 rounded-full bg-emerald-400"
              : "h-2 w-2 rounded-full bg-amber-400"
          }
        />
        <span className={account ? "truncate text-zinc-200" : "truncate text-zinc-500"}>
          {account?.display_name || account?.username || account?.platform_user_id || "Not connected"}
        </span>
      </div>
    </Field>
  );
}

function HeaderSwitch({
  checked,
  onChange,
  disabled,
  label,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet-400/70 disabled:cursor-not-allowed disabled:opacity-40 ${
        checked ? "border-violet-400/50 bg-violet-600" : "border-white/15 bg-ink-700"
      }`}
    >
      <span
        className="absolute top-0.5 h-[18px] w-[18px] rounded-full bg-white shadow transition-all"
        style={{ left: checked ? 22 : 3 }}
      />
    </button>
  );
}

export function AutoProcessConfigPanel({ value, onChange, disabled = false }: AutoProcessConfigPanelProps) {
  const accountsQuery = useAccounts();
  const musicQuery = useMusic();
  const accounts = accountsQuery.data?.items ?? [];
  const tracks = musicQuery.data?.items ?? [];
  const caption = value.caption;
  const render = value.render;
  const youtube = value.youtube;
  const instagram = value.instagram;
  const publishing = value.publishing;

  const updateCaption = (patch: Partial<AutoProcessConfig["caption"]>) =>
    onChange({ ...value, caption: { ...value.caption, ...patch } });
  const updateRender = (patch: Partial<AutoProcessConfig["render"]>) =>
    onChange({ ...value, render: { ...value.render, ...patch } });
  const updateYouTube = (patch: Partial<AutoProcessConfig["youtube"]>) =>
    onChange({ ...value, youtube: { ...value.youtube, ...patch } });
  const updateInstagram = (patch: Partial<AutoProcessConfig["instagram"]>) =>
    onChange({ ...value, instagram: { ...value.instagram, ...patch } });
  const updatePublishing = (patch: Partial<AutoProcessConfig["publishing"]>) =>
    onChange({ ...value, publishing: { ...value.publishing, ...patch } });

  const youtubeMissing = youtube.enabled && !accounts.some((account) => account.platform === "youtube" && account.connected);
  const instagramMissing =
    instagram.enabled && !accounts.some((account) => account.platform === "instagram" && account.connected);
  const publicNeedsConfirmation =
    publishing.mode === "publish" && youtube.enabled && youtube.visibility === "public" && !publishing.confirm_public;
  const instagramMediaMissing =
    instagram.enabled && accountsQuery.data != null && !accountsQuery.data.instagram_media_ready;

  return (
    <div className="space-y-5">
      <Card className="p-5">
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-violet-500/25 bg-violet-500/10 text-violet-300">
            <Type className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0">
            <h3 className="font-display text-sm font-semibold text-white">Captions</h3>
            <p className="text-[11px] text-zinc-500">Animated, word-level captions burned into every clip.</p>
          </div>
          <Badge tone={caption.enabled ? "violet" : "slate"} className="ml-auto">
            {caption.enabled ? "Enabled" : "Off"}
          </Badge>
        </div>

        <Toggle
          checked={caption.enabled}
          onChange={(enabled) => updateCaption({ enabled })}
          label="Burn animated captions"
          description="Captions are rendered into the MP4, so they survive every platform upload."
          disabled={disabled}
        />

        {caption.enabled ? (
          <div className="mt-4 grid gap-5 lg:grid-cols-[minmax(0,1fr)_200px]">
            <div className="space-y-4">
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Preset">
                  <Select
                    value={caption.preset}
                    disabled={disabled}
                    onChange={(event) =>
                      updateCaption({ preset: event.target.value as AutoProcessConfig["caption"]["preset"] })
                    }
                  >
                    <option value="modern_podcast">Modern podcast</option>
                    <option value="minimal">Minimal</option>
                    <option value="bold_viral">Bold viral</option>
                    <option value="cinematic">Cinematic</option>
                  </Select>
                </Field>
                <Field label="Animation">
                  <Select
                    value={caption.animation}
                    disabled={disabled}
                    onChange={(event) =>
                      updateCaption({ animation: event.target.value as AutoProcessConfig["caption"]["animation"] })
                    }
                  >
                    {CAPTION_ANIMATION_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Font">
                  <Input
                    value={caption.font}
                    disabled={disabled}
                    onChange={(event) => updateCaption({ font: event.target.value })}
                    placeholder="Arial"
                    list="auto-process-fonts"
                  />
                  <datalist id="auto-process-fonts">
                    {["Arial", "Inter", "Verdana", "Georgia", "Impact", "Segoe UI", "Arial Black"].map((font) => (
                      <option key={font} value={font} />
                    ))}
                  </datalist>
                </Field>
                <Field label="Position">
                  <Select
                    value={caption.position}
                    disabled={disabled}
                    onChange={(event) =>
                      updateCaption({ position: event.target.value as AutoProcessConfig["caption"]["position"] })
                    }
                  >
                    {CAPTION_POSITION_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>

              <Slider
                label="Caption size"
                value={caption.size}
                min={24}
                max={140}
                step={1}
                valueLabel={`${caption.size}px`}
                onChange={(size) => updateCaption({ size })}
                hint="Scaled to the output height, so 720p and 1080p look the same."
              />

              <div className="grid gap-4 sm:grid-cols-2">
                <ColorField
                  label="Text colour"
                  value={caption.text_color}
                  onChange={(text_color) => updateCaption({ text_color })}
                  disabled={disabled}
                />
                <ColorField
                  label="Highlight colour"
                  value={caption.highlight_color}
                  onChange={(highlight_color) => updateCaption({ highlight_color })}
                  disabled={disabled}
                />
                <Field label="Background">
                  <Select
                    value={caption.background}
                    disabled={disabled}
                    onChange={(event) =>
                      updateCaption({ background: event.target.value as AutoProcessConfig["caption"]["background"] })
                    }
                  >
                    {CAPTION_BACKGROUND_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <ColorField
                  label="Background colour"
                  value={caption.background_color}
                  onChange={(background_color) => updateCaption({ background_color })}
                  disabled={disabled || caption.background === "none"}
                />
                <ColorField
                  label="Outline colour"
                  value={caption.outline_color}
                  onChange={(outline_color) => updateCaption({ outline_color })}
                  disabled={disabled || !caption.outline}
                />
                <div className="flex flex-col justify-end">
                  <Toggle
                    checked={caption.outline}
                    onChange={(outline) => updateCaption({ outline })}
                    label="Outline"
                    description="Keeps text legible over busy footage."
                    disabled={disabled}
                  />
                </div>
              </div>

              {caption.outline ? (
                <Slider
                  label="Outline width"
                  value={caption.outline_width}
                  min={0}
                  max={14}
                  step={0.5}
                  valueLabel={`${caption.outline_width}px`}
                  onChange={(outline_width) => updateCaption({ outline_width })}
                />
              ) : null}

              <div className="grid gap-3 sm:grid-cols-2">
                <Toggle
                  checked={caption.shadow}
                  onChange={(shadow) => updateCaption({ shadow })}
                  label="Soft shadow"
                  description="Adds depth when no outline is used."
                  disabled={disabled}
                />
                <Toggle
                  checked={caption.uppercase}
                  onChange={(uppercase) => updateCaption({ uppercase })}
                  label="Uppercase"
                  description="Common for high-energy Shorts."
                  disabled={disabled}
                />
              </div>
            </div>

            <div className="lg:sticky lg:top-4 lg:self-start">
              <CaptionPreview config={value} />
            </div>
          </div>
        ) : null}
      </Card>

      <Card className="p-5">
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-sky-500/25 bg-sky-500/10 text-sky-300">
            <Film className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0">
            <h3 className="font-display text-sm font-semibold text-white">Rendering</h3>
            <p className="text-[11px] text-zinc-500">Resolution, quality, audio and clip selection.</p>
          </div>
          <Badge tone="sky" className="ml-auto">
            MP4 · H.264
          </Badge>
        </div>

        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label="Resolution"
              hint="720p renders roughly twice as fast; the aspect ratio never changes."
            >
              <SegmentedControl
                value={render.resolution}
                onChange={(resolution) => updateRender({ resolution })}
                options={[
                  { value: "720p", label: "720p" },
                  { value: "1080p", label: "1080p" },
                ]}
                className="w-full justify-center"
              />
            </Field>
            <Field
              label="Aspect ratio"
              hint="Preserve keeps the ratio chosen while clipping. Only override it deliberately."
            >
              <Select
                value={render.aspect_ratio ?? ""}
                disabled={disabled}
                onChange={(event) =>
                  updateRender({ aspect_ratio: (event.target.value || null) as AspectRatio | null })
                }
              >
                <option value="">Preserve clip ratio</option>
                <option value="9:16">{ASPECT_LABELS["9:16"]}</option>
                <option value="1:1">{ASPECT_LABELS["1:1"]}</option>
                <option value="16:9">{ASPECT_LABELS["16:9"]}</option>
              </Select>
            </Field>
          </div>

          <Slider
            label="Quality (CRF)"
            value={render.quality}
            min={12}
            max={32}
            step={1}
            valueLabel={`CRF ${render.quality}`}
            onChange={(quality) => updateRender({ quality })}
            hint="Lower is higher quality and larger. 18 matches the app default."
          />

          <Slider
            label="Clips to process"
            value={value.max_clips}
            min={1}
            max={20}
            step={1}
            valueLabel={`${value.max_clips}`}
            onChange={(max_clips) => onChange({ ...value, max_clips })}
            hint="Uses the highest-ranked clips unless you hand-pick them in the clip studio."
          />

          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Background music" hint="Optional. Volume is mixed under the original audio.">
              <div className="relative">
                <Music2 className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-500" />
                <Select
                  value={render.music_track ?? ""}
                  disabled={disabled}
                  onChange={(event) => updateRender({ music_track: event.target.value || null })}
                  className="pl-9"
                >
                  <option value="">No music</option>
                  {tracks.map((track) => (
                    <option key={track.name} value={track.name}>
                      {track.name}
                    </option>
                  ))}
                </Select>
              </div>
            </Field>
            <div className="flex items-end">
              <Toggle
                checked={render.burn_captions}
                onChange={(burn_captions) => updateRender({ burn_captions })}
                label="Permanently embed captions"
                description="Disable to render clean video even when captions are configured."
                disabled={disabled || !caption.enabled}
              />
            </div>
          </div>

          {render.music_track ? (
            <Slider
              label="Music volume"
              value={Math.round(render.music_volume * 100)}
              min={0}
              max={100}
              step={1}
              valueLabel={`${Math.round(render.music_volume * 100)}%`}
              onChange={(percent) => updateRender({ music_volume: percent / 100 })}
            />
          ) : null}
        </div>
      </Card>

      <div className="grid gap-5 xl:grid-cols-2">
        <Card className="p-5">
          <div className="mb-4 flex flex-wrap items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-red-500/25 bg-red-500/10 text-red-300">
              <Youtube className="h-3.5 w-3.5" />
            </span>
            <div className="min-w-0">
              <h3 className="font-display text-sm font-semibold text-white">YouTube Shorts</h3>
              <p className="text-[11px] text-zinc-500">Configured separately from Instagram.</p>
            </div>
            <div className="ml-auto">
              <HeaderSwitch
                checked={youtube.enabled}
                onChange={(enabled) => updateYouTube({ enabled })}
                disabled={disabled}
                label="Enable YouTube Shorts"
              />
            </div>
          </div>

          {youtube.enabled ? (
            <div className="space-y-4">
              {youtubeMissing ? (
                <Alert tone="amber" title="Connect YouTube first">
                  Publishing will fail until an account is connected.{" "}
                  <Link to="/settings" className="underline">
                    Open settings
                  </Link>
                </Alert>
              ) : null}

              <ConnectedAccount platform="youtube" accounts={accounts} />

              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Title override" hint="Blank uses the AI-generated title.">
                  <Input
                    value={youtube.title}
                    disabled={disabled}
                    onChange={(event) => updateYouTube({ title: event.target.value.slice(0, 100) })}
                    placeholder="AI-generated from the clip"
                    maxLength={100}
                  />
                </Field>
                <Field label="Visibility">
                  <Select
                    value={youtube.visibility}
                    disabled={disabled}
                    onChange={(event) =>
                      updateYouTube({ visibility: event.target.value as AutoProcessConfig["youtube"]["visibility"] })
                    }
                  >
                    <option value="private">Private</option>
                    <option value="unlisted">Unlisted</option>
                    <option value="public">Public</option>
                  </Select>
                </Field>
              </div>

              <Field label="Description override" hint="Blank uses the AI-generated description and hashtags.">
                <Textarea
                  value={youtube.description}
                  disabled={disabled}
                  onChange={(event) => updateYouTube({ description: event.target.value.slice(0, 5000) })}
                  placeholder="AI-generated from the clip transcript"
                  maxLength={5000}
                />
              </Field>

              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Tags" hint="Comma separated, merged with AI tags.">
                  <Input
                    value={joinList(youtube.tags)}
                    disabled={disabled}
                    onChange={(event) => updateYouTube({ tags: splitList(event.target.value) })}
                    placeholder="shorts, podcast, highlights"
                  />
                </Field>
                <Field label="Keywords" hint="Extra search terms, also sent as tags.">
                  <Input
                    value={joinList(youtube.keywords)}
                    disabled={disabled}
                    onChange={(event) => updateYouTube({ keywords: splitList(event.target.value) })}
                    placeholder="growth, founder story"
                  />
                </Field>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Category">
                  <Select
                    value={youtube.category_id}
                    disabled={disabled}
                    onChange={(event) => updateYouTube({ category_id: event.target.value })}
                  >
                    {YOUTUBE_CATEGORIES.map((category) => (
                      <option key={category.id} value={category.id}>
                        {category.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <div className="flex flex-col justify-end gap-2">
                  <Toggle
                    checked={youtube.made_for_kids}
                    onChange={(made_for_kids) => updateYouTube({ made_for_kids })}
                    label="Made for kids"
                    disabled={disabled}
                  />
                </div>
              </div>

              <Toggle
                checked={youtube.use_custom_thumbnail}
                onChange={(use_custom_thumbnail) => updateYouTube({ use_custom_thumbnail })}
                label="Use custom thumbnail"
                description="Best effort. YouTube may reject custom thumbnails for some accounts."
                disabled={disabled}
              />
            </div>
          ) : (
            <p className="text-xs text-zinc-500">YouTube Shorts will be skipped for every clip.</p>
          )}
        </Card>

        <Card className="p-5">
          <div className="mb-4 flex flex-wrap items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-pink-500/25 bg-pink-500/10 text-pink-300">
              <Instagram className="h-3.5 w-3.5" />
            </span>
            <div className="min-w-0">
              <h3 className="font-display text-sm font-semibold text-white">Instagram Reels</h3>
              <p className="text-[11px] text-zinc-500">Instagram Login, configured separately.</p>
            </div>
            <div className="ml-auto">
              <HeaderSwitch
                checked={instagram.enabled}
                onChange={(enabled) => updateInstagram({ enabled })}
                disabled={disabled}
                label="Enable Instagram Reels"
              />
            </div>
          </div>

          {instagram.enabled ? (
            <div className="space-y-4">
              {instagramMissing ? (
                <Alert tone="amber" title="Connect Instagram first">
                  Publishing will fail until an account is connected.{" "}
                  <Link to="/settings" className="underline">
                    Open settings
                  </Link>
                </Alert>
              ) : null}
              {instagramMediaMissing ? (
                <Alert tone="amber" title="Public media URL required">
                  Instagram must fetch the render from a public HTTPS URL. Set{" "}
                  <span className="font-mono">PUBLIC_BASE_URL</span> and restart the backend.
                </Alert>
              ) : null}

              <ConnectedAccount platform="instagram" accounts={accounts} />

              <Field label="Caption override" hint="Blank uses the AI-generated caption.">
                <Textarea
                  value={instagram.caption}
                  disabled={disabled}
                  onChange={(event) => updateInstagram({ caption: event.target.value.slice(0, 2200) })}
                  placeholder="AI-generated from the clip transcript"
                  maxLength={2200}
                />
              </Field>

              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Hashtags" hint="Comma separated. Up to 30 are sent.">
                  <Input
                    value={joinList(instagram.hashtags)}
                    disabled={disabled}
                    onChange={(event) => updateInstagram({ hashtags: splitList(event.target.value) })}
                    placeholder="#reels, #shorts"
                  />
                </Field>
                <Field label="Mentions" hint="Optional @handles, one per entry.">
                  <Input
                    value={joinList(instagram.mentions)}
                    disabled={disabled}
                    onChange={(event) => updateInstagram({ mentions: splitList(event.target.value) })}
                    placeholder="@creator"
                  />
                </Field>
              </div>

              <Toggle
                checked={instagram.share_to_feed}
                onChange={(share_to_feed) => updateInstagram({ share_to_feed })}
                label="Also share to feed"
                description="Publishes the Reel to the profile feed as well."
                disabled={disabled}
              />

              <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] p-3 text-[11px] leading-relaxed text-zinc-500">
                <span className="font-medium text-zinc-400">Not supported by the Instagram API:</span> collaborators,
                location tags, trial Reels and scheduled publishing. ClipForge never pretends these were applied.
              </div>
            </div>
          ) : (
            <p className="text-xs text-zinc-500">Instagram Reels will be skipped for every clip.</p>
          )}
        </Card>
      </div>

      <Card className="p-5">
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
            <ShieldCheck className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0">
            <h3 className="font-display text-sm font-semibold text-white">Publishing preferences</h3>
            <p className="text-[11px] text-zinc-500">The safe default is render and save, with explicit approval.</p>
          </div>
          <Badge tone={publishing.mode === "save_only" ? "emerald" : "amber"} className="ml-auto">
            {publishing.mode === "save_only" ? "Save only" : "Publish"}
          </Badge>
        </div>

        <div className="space-y-4">
          <Field
            label="After rendering"
            hint="Save-only never uploads. Publishing still honours the approval and confirmation settings below."
          >
            <SegmentedControl
              value={publishing.mode}
              onChange={(mode) => updatePublishing({ mode })}
              options={[
                { value: "save_only", label: "Save only" },
                { value: "publish", label: "Publish automatically" },
              ]}
              className="w-full justify-center sm:w-auto"
            />
          </Field>

          {publishing.mode === "publish" ? (
            <>
              <Toggle
                checked={publishing.require_approval}
                onChange={(require_approval) => updatePublishing({ require_approval })}
                label="Require manual approval"
                description="Each clip waits for you to review its metadata and press Approve before uploading."
                disabled={disabled}
              />
              <Toggle
                checked={publishing.confirm_public}
                onChange={(confirm_public) => updatePublishing({ confirm_public })}
                label="I confirm public uploads"
                description="Required when YouTube visibility is public. Leave off to keep uploads private or unlisted."
                disabled={disabled}
              />
              {publicNeedsConfirmation ? (
                <Alert tone="amber" title="Public YouTube uploads need confirmation">
                  Turn on “I confirm public uploads”, or set YouTube visibility to private or unlisted.
                </Alert>
              ) : null}
            </>
          ) : null}

          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3 text-[11px] text-zinc-400">
            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
            {describePublishing(value)}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-500">
            <Send className="h-3.5 w-3.5" />
            Each clip is processed independently. One failure never stops the others.
            <Link to="/settings" className="ml-auto inline-flex items-center gap-1 text-violet-300 underline">
              <Settings2 className="h-3 w-3" /> Account settings
            </Link>
          </div>
        </div>
      </Card>

      <div className="flex items-start gap-2 rounded-xl border border-white/[0.06] bg-white/[0.015] p-3 text-[10px] leading-relaxed text-zinc-500">
        <Captions className="mt-0.5 h-3.5 w-3.5 shrink-0 text-violet-300" />
        Captions, renders and metadata are produced locally. OAuth tokens stay on the backend and are never sent to this
        screen.
      </div>
    </div>
  );
}
