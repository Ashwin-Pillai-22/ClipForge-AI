import { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Instagram,
  KeyRound,
  Link2,
  RefreshCw,
  ShieldCheck,
  Unlink,
  Youtube,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatDate } from "../lib/format";
import { queryKeys, useAccounts, useAutoEditSettings, useCapabilities } from "../lib/queries";
import { EDITING_PRESETS, defaultAutoProcessConfig } from "../lib/autoProcess";
import type { Account, AutoEditSettingsUpdate, SocialPlatform } from "../lib/types";
import { useToast } from "../components/Toasts";
import { AutoProcessConfigPanel } from "../components/AutoProcessConfigPanel";
import {
  Alert,
  Badge,
  Button,
  Card,
  Field,
  PageHeader,
  SectionHeader,
  Select,
  Skeleton,
  Toggle,
} from "../components/ui";

const PLATFORM_META: Record<
  SocialPlatform,
  { name: string; icon: typeof Youtube; accent: string; blurb: string }
> = {
  youtube: {
    name: "YouTube",
    icon: Youtube,
    accent: "text-red-400 border-red-500/30 bg-red-500/10",
    blurb: "Publish rendered clips as YouTube Shorts with title, description, tags, category, privacy and a custom thumbnail.",
  },
  instagram: {
    name: "Instagram",
    icon: Instagram,
    accent: "text-pink-400 border-pink-500/30 bg-pink-500/10",
    blurb: "Publish rendered clips as Reels through the official Instagram API. Creator or Business accounts only.",
  },
};

function expiryLabel(account: Account): string {
  if (account.expires_in_sec == null) return "No expiry reported";
  if (account.expires_in_sec <= 0) return "Expired";
  const days = Math.floor(account.expires_in_sec / 86_400);
  if (days >= 1) return `Expires in ${days} day${days === 1 ? "" : "s"}`;
  const hours = Math.max(1, Math.floor(account.expires_in_sec / 3_600));
  return `Expires in ${hours} hour${hours === 1 ? "" : "s"}`;
}

function AccountCard({ account }: { account: Account }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const meta = PLATFORM_META[account.platform];
  const Icon = meta.icon;

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.accounts });
  };

  const connect = useMutation({
    mutationFn: () => api.connectAccount(account.platform, "/settings"),
    onSuccess: (result) => {
      if (!result.authorize_url) {
        toast.error("Could not start the connection", result.message);
        return;
      }
      window.location.href = result.authorize_url;
    },
    onError: (error) => toast.error(`Could not connect ${meta.name}`, errorMessage(error)),
  });

  const disconnect = useMutation({
    mutationFn: () => api.disconnectAccount(account.platform),
    onSuccess: (result) => {
      toast.success("Account disconnected", result.message);
      invalidate();
    },
    onError: (error) => toast.error(`Could not disconnect ${meta.name}`, errorMessage(error)),
  });

  const refresh = useMutation({
    mutationFn: () => api.refreshAccount(account.platform),
    onSuccess: (result) => {
      toast.success("Token refreshed", result.message);
      invalidate();
    },
    onError: (error) => toast.error("Token refresh failed", errorMessage(error)),
  });

  const statusTone = account.connected
    ? account.status === "EXPIRED"
      ? "amber"
      : "emerald"
    : "slate";

  return (
    <Card className="flex flex-col p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <span className={cn("flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border", meta.accent)}>
            <Icon className="h-5 w-5" />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-display text-sm font-semibold text-white">{meta.name}</h3>
              <Badge tone={statusTone} dot>
                {account.connected ? (account.status === "EXPIRED" ? "Needs reconnect" : "Connected") : "Not connected"}
              </Badge>
              {!account.configured ? <Badge tone="amber">backend not configured</Badge> : null}
            </div>
            {account.connected ? (
              <p className="mt-0.5 truncate text-xs text-zinc-400">
                {account.display_name || account.username || account.platform_user_id}
                {account.account_type ? ` · ${account.account_type.toLowerCase()}` : ""}
              </p>
            ) : (
              <p className="mt-0.5 text-xs text-zinc-500">No account linked yet</p>
            )}
          </div>
        </div>
        {account.connected && account.avatar_url ? (
          <img
            src={account.avatar_url}
            alt=""
            className="h-9 w-9 shrink-0 rounded-full border border-white/10 object-cover"
            referrerPolicy="no-referrer"
          />
        ) : null}
      </div>

      <p className="mt-3 text-xs leading-relaxed text-zinc-500">{meta.blurb}</p>

      {account.connected ? (
        <div className="mt-3 grid grid-cols-2 gap-2 text-[11px]">
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">Token</div>
            <div className="mt-0.5 text-zinc-300">{expiryLabel(account)}</div>
          </div>
          <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">Connected</div>
            <div className="mt-0.5 text-zinc-300">{formatDate(account.connected_at, false)}</div>
          </div>
          <div className="col-span-2 rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">
              {account.platform === "youtube" ? "Channel ID" : "Instagram account ID"}
            </div>
            <div className="mt-0.5 truncate font-mono text-[10px] text-zinc-300">
              {account.platform_user_id || "—"}
            </div>
          </div>
        </div>
      ) : null}

      {account.connected && account.scopes.length ? (
        <div className="mt-2 flex flex-wrap gap-1">
          {account.scopes.map((scope) => (
            <span
              key={scope}
              className="rounded-md border border-white/[0.06] bg-ink-900/60 px-1.5 py-0.5 font-mono text-[9px] text-zinc-500"
            >
              {scope}
            </span>
          ))}
        </div>
      ) : null}

      {account.last_error ? (
        <Alert tone="rose" className="mt-3" title="Last error">
          {account.last_error}
        </Alert>
      ) : null}

      {account.setup_hint ? (
        <Alert tone={account.configured ? "sky" : "amber"} className="mt-3">
          {account.setup_hint}
        </Alert>
      ) : null}

      {!account.configured ? (
        <div className="mt-3 rounded-lg border border-white/[0.06] bg-ink-900/50 p-2.5">
          <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-500">
            <KeyRound className="h-3 w-3" /> Required scopes
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1">
            {account.required_scopes.map((scope) => (
              <span
                key={scope}
                className="rounded-md border border-white/[0.06] bg-ink-900/60 px-1.5 py-0.5 font-mono text-[9px] text-zinc-500"
              >
                {scope}
              </span>
            ))}
          </div>
        </div>
      ) : null}

      <div className="mt-auto flex flex-wrap items-center gap-2 pt-4">
        {account.connected ? (
          <>
            <Button
              size="sm"
              variant="secondary"
              icon={<RefreshCw className="h-3.5 w-3.5" />}
              loading={refresh.isPending}
              onClick={() => refresh.mutate()}
            >
              Refresh token
            </Button>
            <Button
              size="sm"
              variant="outline"
              icon={<Link2 className="h-3.5 w-3.5" />}
              loading={connect.isPending}
              onClick={() => connect.mutate()}
            >
              Reconnect
            </Button>
            <Button
              size="sm"
              variant="danger"
              icon={<Unlink className="h-3.5 w-3.5" />}
              loading={disconnect.isPending}
              onClick={() => {
                if (window.confirm(`Disconnect ${meta.name}? Scheduled uploads for this platform will stop.`)) {
                  disconnect.mutate();
                }
              }}
            >
              Disconnect
            </Button>
          </>
        ) : (
          <Button
            size="sm"
            variant="primary"
            icon={<Link2 className="h-3.5 w-3.5" />}
            loading={connect.isPending}
            disabled={!account.configured}
            onClick={() => connect.mutate()}
          >
            Connect {meta.name}
          </Button>
        )}
      </div>
    </Card>
  );
}

function SetupNote({
  title,
  children,
  done,
}: {
  title: string;
  children: React.ReactNode;
  done?: boolean;
}) {
  return (
    <div className="flex gap-3 rounded-xl border border-white/[0.06] bg-white/[0.015] p-3">
      <div className="mt-0.5 shrink-0">
        {done ? (
          <CheckCircle2 className="h-4 w-4 text-emerald-400" />
        ) : (
          <AlertTriangle className="h-4 w-4 text-amber-400" />
        )}
      </div>
      <div className="min-w-0">
        <div className="text-xs font-semibold text-zinc-200">{title}</div>
        <div className="mt-1 text-[11px] leading-relaxed text-zinc-500">{children}</div>
      </div>
    </div>
  );
}

function AutoEditSection() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const accounts = useAccounts();
  const settings = useAutoEditSettings();
  const [form, setForm] = useState<AutoEditSettingsUpdate | null>(null);

  useEffect(() => {
    if (settings.data) {
      setForm({
        auto_edit_enabled: settings.data.auto_edit_enabled,
        auto_upload_enabled: settings.data.auto_upload_enabled,
        output_format: settings.data.output_format,
        upload_destination: settings.data.upload_destination,
        preset: settings.data.preset,
        allow_public_uploads: settings.data.allow_public_uploads,
        config: settings.data.config,
      });
    }
  }, [settings.data]);

  const youtubeConnected = Boolean(accounts.data?.items.some((item) => item.platform === "youtube" && item.connected));
  const save = useMutation({
    mutationFn: () => api.updateAutoEditSettings(form ?? {}),
    onSuccess: () => {
      toast.success("Auto Edit & Upload saved", "New clips will use these defaults.");
      void queryClient.invalidateQueries({ queryKey: queryKeys.autoEditSettings });
    },
    onError: (error) => toast.error("Could not save settings", errorMessage(error)),
  });

  if (settings.isLoading || !form) {
    return <Skeleton className="h-96 w-full" />;
  }
  if (settings.isError) {
    return <Alert tone="rose" title="Could not load Auto Edit settings">{errorMessage(settings.error)}</Alert>;
  }

  const patch = (next: Partial<AutoEditSettingsUpdate>) => setForm((current) => ({ ...(current ?? {}), ...next }));
  const config = form.config ?? defaultAutoProcessConfig();
  const presetDescription = EDITING_PRESETS.find((preset) => preset.value === (form.preset ?? "viral_shorts"))?.description;

  return (
    <Card className="p-4">
      <SectionHeader
        eyebrow="Automation"
        title="Auto Edit & Upload"
        description="One-click setup: every generated clip is transcribed, captioned, framed and rendered in the background. Uploads only happen when you enable them and a YouTube channel is connected."
      />
      {!youtubeConnected ? (
        <Alert tone="sky" className="mt-3" title="Connect YouTube to enable uploads">
          Connect a channel in the accounts section above. Editing works without a channel; uploads stay off until one is connected.
        </Alert>
      ) : null}
      <div className="mt-4 grid gap-3 lg:grid-cols-2">
        <Toggle
          checked={Boolean(form.auto_edit_enabled)}
          onChange={(checked) => patch({ auto_edit_enabled: checked })}
          label="Automatic editing"
          description="Queue detected and live clips for captioning, facecam framing and rendering as soon as they are ready."
        />
        <Toggle
          checked={Boolean(form.auto_upload_enabled)}
          onChange={(checked) => patch({ auto_upload_enabled: checked })}
          disabled={!form.auto_edit_enabled || !youtubeConnected}
          label="Automatic YouTube uploads"
          description="Rendered clips are queued to the connected channel using the visibility configured below."
        />
        <Toggle
          checked={Boolean(form.allow_public_uploads)}
          onChange={(checked) => patch({ allow_public_uploads: checked })}
          disabled={!form.auto_upload_enabled || form.config?.youtube.visibility !== "public"}
          label="Allow automatic public publishing"
          description="Required in addition to Public visibility. Without this, automatic uploads stay private or unlisted."
        />
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Default preset">
            <Select
              value={form.preset ?? "viral_shorts"}
              onChange={(event) => patch({ preset: event.target.value as AutoEditSettingsUpdate["preset"] })}
            >
              {EDITING_PRESETS.map((preset) => (
                <option key={preset.value} value={preset.value}>{preset.label}</option>
              ))}
            </Select>
          </Field>
          <Field label="Output format">
            <Select
              value={form.output_format ?? "9:16"}
              onChange={(event) => patch({ output_format: event.target.value as AutoEditSettingsUpdate["output_format"] })}
            >
              <option value="9:16">9:16 Shorts</option>
              <option value="16:9">16:9 standard</option>
            </Select>
          </Field>
          <Field label="Destination">
            <Select
              value={form.upload_destination ?? "shorts"}
              onChange={(event) => patch({ upload_destination: event.target.value as AutoEditSettingsUpdate["upload_destination"] })}
            >
              <option value="shorts">YouTube Shorts</option>
              <option value="regular">Regular video</option>
            </Select>
          </Field>
          <Field label="Visibility">
            <Select
              value={config.youtube.visibility}
              onChange={(event) =>
                patch({
                  config: { ...config, youtube: { ...config.youtube, visibility: event.target.value as typeof config.youtube.visibility } },
                })
              }
            >
              <option value="private">Private</option>
              <option value="unlisted">Unlisted</option>
              <option value="public">Public</option>
            </Select>
          </Field>
        </div>
        {presetDescription ? <p className="mt-2 text-[11px] text-zinc-500">{presetDescription}</p> : null}
      </div>
      <div className="mt-4">
        <SectionHeader
          eyebrow="Defaults"
          title="Caption, layout and publishing details"
          description="These values seed new projects and automatic runs. Public uploads still require the explicit toggle above."
        />
        <div className="mt-3">
          <AutoProcessConfigPanel value={config} onChange={(next) => patch({ config: next })} />
        </div>
      </div>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] text-zinc-600">
          Original clips are preserved. Jobs are durable and resume after a restart; duplicate uploads are prevented by render fingerprint.
        </p>
        <Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>
          Save defaults
        </Button>
      </div>
    </Card>
  );
}

export function SettingsPage() {
  const toast = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const accounts = useAccounts();
  const capabilities = useCapabilities();
  const [handled, setHandled] = useState(false);

  const connectResult = searchParams.get("connect");

  useEffect(() => {
    if (handled || !connectResult) return;
    setHandled(true);
    const platform = searchParams.get("platform") ?? "account";
    const message = searchParams.get("message") ?? "";
    const account = searchParams.get("account") ?? "";
    const name = platform === "youtube" ? "YouTube" : platform === "instagram" ? "Instagram" : "account";
    if (connectResult === "success") {
      toast.success(`${name} connected`, account ? `Signed in as ${account}.` : "You can publish to this platform now.");
    } else {
      toast.error(`${name} connection failed`, message || "The provider did not complete the authorization.");
    }
    const next = new URLSearchParams(searchParams);
    for (const key of ["connect", "platform", "message", "account", "code"]) next.delete(key);
    setSearchParams(next, { replace: true });
  }, [connectResult, handled, searchParams, setSearchParams, toast]);

  const items = useMemo(() => accounts.data?.items ?? [], [accounts.data]);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Settings"
        title="Connected accounts"
        description="Link the platforms ClipForge publishes to. OAuth tokens are encrypted at rest on this machine and are never sent to the browser. Refresh happens automatically before an upload when a token is close to expiry."
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="violet" dot>
            {items.filter((item) => item.connected).length} of 2 connected
          </Badge>
          <Badge tone="emerald">
            <ShieldCheck className="mr-0.5 h-3 w-3" /> encrypted tokens
          </Badge>
        </div>
      </PageHeader>

      {accounts.isLoading ? (
        <div className="grid gap-4 lg:grid-cols-2">
          <Skeleton className="h-80 w-full" />
          <Skeleton className="h-80 w-full" />
        </div>
      ) : accounts.isError ? (
        <Alert tone="rose" title="Could not load connected accounts">
          {errorMessage(accounts.error)}
        </Alert>
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {items.map((account) => (
            <AccountCard key={account.platform} account={account} />
          ))}
        </div>
      )}

      <AutoEditSection />

      <Card className="p-4">
        <SectionHeader
          eyebrow="Setup"
          title="Before your first upload"
          description="Publishing uses the official APIs. These checks must pass on the backend; the app never simulates a successful upload."
        />
        <div className="mt-4 grid gap-2 md:grid-cols-2">
          <SetupNote
            title="YouTube OAuth client"
            done={items.find((item) => item.platform === "youtube")?.configured}
          >
            Create a Google Cloud OAuth 2.0 Web client with the{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">youtube.upload</code> scope and the
            redirect URI shown below. Set{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">YOUTUBE_CLIENT_ID</code> and{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">YOUTUBE_CLIENT_SECRET</code>.
          </SetupNote>
          <SetupNote
            title="Instagram app"
            done={items.find((item) => item.platform === "instagram")?.configured}
          >
            Use an Instagram API app with Instagram Login and the{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">instagram_business_basic</code> +{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">instagram_business_content_publish</code>{" "}
            scopes. Set <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">INSTAGRAM_APP_ID</code> and{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">INSTAGRAM_APP_SECRET</code>.
          </SetupNote>
          <SetupNote
            title="Public HTTPS media URL"
            done={accounts.data?.instagram_media_ready}
          >
            Instagram downloads the rendered MP4 itself, so the backend must be reachable over HTTPS. Set{" "}
            <code className="rounded bg-black/40 px-1 py-0.5 text-[10px] text-zinc-300">PUBLIC_BASE_URL</code> to your tunnel or
            deployed domain (for example an ngrok or Cloudflare Tunnel URL) and restart.
            {accounts.data?.public_base_url ? (
              <span className="mt-1 block break-all font-mono text-[10px] text-zinc-400">
                Current: {accounts.data.public_base_url}
              </span>
            ) : (
              <span className="mt-1 block text-[10px] text-amber-300">PUBLIC_BASE_URL is not set.</span>
            )}
          </SetupNote>
          <SetupNote
            title="Instagram account type"
            done={Boolean(items.find((item) => item.platform === "instagram" && item.connected))}
          >
            Only Creator or Business accounts can publish through the API. Personal accounts must switch account type in
            the Instagram app first. Reels must be vertical 9:16 MP4 (H.264 or HEVC + AAC) and 3 seconds to 15 minutes.
          </SetupNote>
        </div>
        <div className="mt-4 rounded-xl border border-white/[0.06] bg-ink-900/50 p-3">
          <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-zinc-500">OAuth redirect URIs</div>
          <div className="mt-2 space-y-1.5 font-mono text-[11px] text-zinc-400">
            <div className="break-all">
              <span className="text-zinc-600">YouTube · </span>
              {accounts.data?.public_base_url
                ? `${accounts.data.public_base_url.replace(/\/$/, "")}/api/accounts/youtube/callback`
                : "http://localhost:8000/api/accounts/youtube/callback"}
            </div>
            <div className="break-all">
              <span className="text-zinc-600">Instagram · </span>
              {accounts.data?.public_base_url
                ? `${accounts.data.public_base_url.replace(/\/$/, "")}/api/accounts/instagram/callback`
                : "http://localhost:8000/api/accounts/instagram/callback"}
            </div>
          </div>
          <p className="mt-2 text-[10px] leading-relaxed text-zinc-600">
            These must match the provider consoles exactly. If you override them, also set{" "}
            <code className="text-zinc-400">YOUTUBE_REDIRECT_URI</code> or{" "}
            <code className="text-zinc-400">INSTAGRAM_REDIRECT_URI</code> in <code className="text-zinc-400">backend/.env</code>.
          </p>
        </div>
      </Card>

      <Card className="p-4">
        <SectionHeader eyebrow="Environment" title="Local engine" description="Publishing runs alongside the render worker on this machine." />
        <div className="mt-4 grid gap-2 sm:grid-cols-3">
          <div className="rounded-xl border border-white/[0.06] bg-white/[0.015] p-3">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">FFmpeg</div>
            <div className="mt-1 text-xs text-zinc-300">{capabilities.data?.ffmpeg.available ? "Ready" : "Missing"}</div>
          </div>
          <div className="rounded-xl border border-white/[0.06] bg-white/[0.015] p-3">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">FFprobe</div>
            <div className="mt-1 text-xs text-zinc-300">{capabilities.data?.ffprobe.available ? "Ready" : "Missing"}</div>
          </div>
          <div className="rounded-xl border border-white/[0.06] bg-white/[0.015] p-3">
            <div className="text-[10px] uppercase tracking-wide text-zinc-600">Storage</div>
            <div className="mt-1 truncate text-xs text-zinc-300">{capabilities.data?.storage.root ?? "—"}</div>
          </div>
        </div>
        <p className="mt-3 flex items-center gap-1.5 text-[11px] text-zinc-600">
          <ExternalLink className="h-3 w-3" />
          Tokens live in the local database, encrypted with a key derived from{" "}
          <code className="text-zinc-400">APP_SECRET_KEY</code> or a generated secret under{" "}
          <code className="text-zinc-400">STORAGE_ROOT</code>.
        </p>
      </Card>
    </div>
  );
}
