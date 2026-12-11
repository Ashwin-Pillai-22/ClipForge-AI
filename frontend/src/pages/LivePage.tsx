import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  Clapperboard,
  ExternalLink,
  Radio,
  Settings2,
  Sparkles,
  Tv,
  Video,
  Waves,
} from "lucide-react";
import { api } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatDuration, relativeTime, truncate } from "../lib/format";
import {
  DEFAULT_LIVE_CONFIG,
  LIVE_PLATFORM_LABELS,
  LIVE_PLATFORM_SHORT,
  SENSITIVITY_LEVELS,
  SENSITIVITY_LEVEL_HINTS,
  SENSITIVITY_LEVEL_LABELS,
  detectLivePlatform,
  liveSessionTitle,
  resolveSensitivityLevel,
} from "../lib/live";
import { useLivePlatforms, useLiveSessions } from "../lib/queries";
import { LIVE_SESSION_STATUS, isLiveSessionActive } from "../lib/status";
import type { LiveConfig, LivePlatform, LiveSession } from "../lib/types";
import { useToast } from "../components/Toasts";
import { LivePreview } from "../components/live/LivePreview";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  PageHeader,
  SectionHeader,
  SegmentedControl,
  Select,
  Skeleton,
  Slider,
  Toggle,
} from "../components/ui";

function SessionCard({ session }: { session: LiveSession }) {
  const meta = LIVE_SESSION_STATUS[session.status as keyof typeof LIVE_SESSION_STATUS] ?? LIVE_SESSION_STATUS.STOPPED;
  const clips = typeof session.stats_json?.clip_count === "number" ? session.stats_json.clip_count : 0;
  return (
    <Card hover className="overflow-hidden">
      <div className="relative">
        <LivePreview session={session} compact />
        <div className="absolute right-3 top-3">
          <Badge tone={meta.tone} dot>
            {meta.label}
          </Badge>
        </div>
      </div>
      <div className="space-y-3 p-4">
        <div className="min-w-0">
          <div className="truncate font-display text-sm font-semibold text-white" title={liveSessionTitle(session)}>
            {truncate(liveSessionTitle(session), 72)}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500">
            <span>{LIVE_PLATFORM_SHORT[session.platform as LivePlatform] ?? session.platform}</span>
            <span aria-hidden>·</span>
            <span>{formatDuration(session.duration, "compact")}</span>
            {session.chat_available ? (
              <>
                <span aria-hidden>·</span>
                <span className={session.chat_status === "CONNECTED" ? "text-emerald-400" : undefined}>
                  {session.chat_status === "CONNECTED" ? "chat live" : "chat pending"}
                </span>
              </>
            ) : (
              <>
                <span aria-hidden>·</span>
                <span>audio/visual detection</span>
              </>
            )}
          </div>
        </div>
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] text-zinc-500">
            {clips} clip{clips === 1 ? "" : "s"} · {relativeTime(session.created_at)}
          </span>
          <Link to={`/live/${session.id}`}>
            <Button size="sm" variant="secondary" icon={<ArrowRight className="h-3.5 w-3.5" />}>
              {isLiveSessionActive(session.status) ? "Dashboard" : "Review"}
            </Button>
          </Link>
        </div>
      </div>
    </Card>
  );
}

function AdvancedConfig({
  config,
  onChange,
}: {
  config: LiveConfig;
  onChange: (patch: Partial<LiveConfig>) => void;
}) {
  return (
    <div className="space-y-4 rounded-xl border border-white/[0.07] bg-ink-950/40 p-4">
      <Toggle
        checked={config.auto_clip}
        onChange={(checked) => onChange({ auto_clip: checked })}
        label="Auto-clip detected moments"
        description="Generate clips automatically when a moment clears the signal thresholds. Turn off to clip manually."
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <Slider
          label="Pre-event footage"
          value={config.pre_event_sec}
          min={5}
          max={120}
          step={5}
          onChange={(value) => onChange({ pre_event_sec: value })}
          valueLabel={`${config.pre_event_sec}s`}
          hint="How much footage before the spike is included."
        />
        <Slider
          label="Post-event footage"
          value={config.post_event_sec}
          min={2}
          max={60}
          step={1}
          onChange={(value) => onChange({ post_event_sec: value })}
          valueLabel={`${config.post_event_sec}s`}
          hint="Waits for this much footage before generating."
        />
        <Slider
          label="Minimum viral score"
          value={config.min_viral_score}
          min={20}
          max={95}
          step={1}
          onChange={(value) => onChange({ min_viral_score: value })}
          valueLabel={config.min_viral_score.toFixed(0)}
          hint="Higher values mean fewer, stronger clips."
        />
        <Slider
          label="Legacy numeric sensitivity"
          value={config.sensitivity}
          min={0}
          max={1}
          step={0.05}
          onChange={(value) => onChange({ sensitivity: value, sensitivity_level: undefined })}
          valueLabel={config.sensitivity.toFixed(2)}
          hint="Fallback for sessions created before Low/Balanced/High existed. Prefer the level selector above; changing this clears the level."
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Rolling buffer" hint="Older footage is discarded first; generated clips are never deleted.">
          <Select
            value={String(config.buffer_seconds)}
            onChange={(event) => onChange({ buffer_seconds: Number(event.target.value) })}
          >
            {[60, 90, 120, 180, 300].map((value) => (
              <option key={value} value={value}>
                {value}s
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Segment length" hint="2–4 second FFmpeg segments. 3s is a good default.">
          <Select value={String(config.segment_sec)} onChange={(event) => onChange({ segment_sec: Number(event.target.value) })}>
            {[2, 3, 4].map((value) => (
              <option key={value} value={value}>
                {value}s
              </option>
            ))}
          </Select>
        </Field>
      </div>
    </div>
  );
}

export function LivePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const platforms = useLivePlatforms();
  const sessions = useLiveSessions();

  const [url, setUrl] = useState("");
  const [platform, setPlatform] = useState<LivePlatform | "auto">("auto");
  const [config, setConfig] = useState<LiveConfig>(DEFAULT_LIVE_CONFIG);
  const [showAdvanced, setShowAdvanced] = useState(false);

  const detected = useMemo(() => detectLivePlatform(url), [url]);
  const effectivePlatform = platform === "auto" ? detected : platform;
  const ffmpegReady = platforms.data ? platforms.data.ffmpeg && platforms.data.ffprobe : true;
  const activeSessions = (sessions.data?.items ?? []).filter((session) => isLiveSessionActive(session.status));
  const recentSessions = (sessions.data?.items ?? []).filter((session) => !isLiveSessionActive(session.status));

  const connect = useMutation({
    mutationFn: () =>
      api.createLiveSession({
        url: url.trim(),
        platform: platform === "auto" ? detected : platform,
        config,
      }),
    onSuccess: (session) => {
      toast.success("Connecting to live stream", "The dashboard reports the real status once FFmpeg produces segments.");
      void queryClient.invalidateQueries({ queryKey: ["live-sessions"] });
      navigate(`/live/${session.id}`);
    },
    onError: (error) => toast.error("Could not connect", errorMessage(error)),
  });

  const canConnect = Boolean(url.trim()) && Boolean(effectivePlatform) && ffmpegReady && !connect.isPending;

  return (
    <div className="space-y-7">
      <PageHeader
        eyebrow="Live capture"
        title="Clip from live"
        description="Monitor chat and audio/visual signals to detect engaging moments, then capture correctly-timestamped clips. Generated clips land in a separate Live Clips library and reuse the existing editor, captions, rendering and publishing."
        actions={
          <Link to="/live-clips">
            <Button variant="secondary" icon={<Clapperboard className="h-4 w-4" />}>
              Live Clips
            </Button>
          </Link>
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.65fr)_minmax(300px,1fr)]">
        <Card className="p-5 sm:p-6">
          <SectionHeader
            eyebrow="New session"
            title="Connect a stream"
            description="Paste a YouTube Live, Twitch or direct .m3u8 URL. Capture and chat monitoring run on the backend, independent of this browser tab."
          />

          <div className="mt-5 space-y-4">
            <Field
              label="Stream URL"
              hint={
                detected
                  ? `Detected ${LIVE_PLATFORM_LABELS[detected]}.`
                  : "Examples: https://www.youtube.com/watch?v=… · https://www.twitch.tv/channel · https://host/live.m3u8"
              }
            >
              <Input
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://www.youtube.com/watch?v=…"
                autoComplete="off"
                spellCheck={false}
              />
            </Field>

            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Platform" hint="Auto uses the URL. Override only when the URL is a generic manifest.">
                <Select value={platform} onChange={(event) => setPlatform(event.target.value as LivePlatform | "auto")}>
                  <option value="auto">Auto-detect{detected ? ` (${LIVE_PLATFORM_SHORT[detected]})` : ""}</option>
                  <option value="youtube">YouTube Live</option>
                  <option value="twitch">Twitch</option>
                  <option value="hls">Direct HLS (.m3u8)</option>
                </Select>
              </Field>
              <Field label="Auto-clipping">
                <Select
                  value={config.auto_clip ? "on" : "off"}
                  onChange={(event) => setConfig((current) => ({ ...current, auto_clip: event.target.value === "on" }))}
                >
                  <option value="on">On — detect and clip spikes</option>
                  <option value="off">Off — manual clips only</option>
                </Select>
              </Field>
            </div>

            <Field
              label="Detection sensitivity"
              hint={SENSITIVITY_LEVEL_HINTS[resolveSensitivityLevel(config)]}
            >
              <SegmentedControl
                className="w-fit"
                value={resolveSensitivityLevel(config)}
                options={SENSITIVITY_LEVELS.map((level) => ({ value: level, label: SENSITIVITY_LEVEL_LABELS[level] }))}
                onChange={(level) => setConfig((current) => ({ ...current, sensitivity_level: level }))}
              />
            </Field>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                icon={<Settings2 className="h-3.5 w-3.5" />}
                onClick={() => setShowAdvanced((value) => !value)}
              >
                {showAdvanced ? "Hide" : "Show"} detection settings
              </Button>
              <span className="text-[11px] text-zinc-500">
                {SENSITIVITY_LEVEL_LABELS[resolveSensitivityLevel(config)]} · {config.pre_event_sec}s before ·{" "}
                {config.post_event_sec}s after · min score {config.min_viral_score.toFixed(0)}
              </span>
            </div>

            {showAdvanced ? (
              <AdvancedConfig
                config={config}
                onChange={(patch) => setConfig((current) => ({ ...current, ...patch }))}
              />
            ) : null}

            {!ffmpegReady && platforms.data ? (
              <Alert tone="rose" title="FFmpeg is not available">
                Capture needs FFmpeg and FFprobe. Install them and set <code>FFMPEG_BINARY</code> /{" "}
                <code>FFPROBE_BINARY</code> in <code>backend/.env</code>, then restart the backend.
              </Alert>
            ) : null}

            {effectivePlatform === "youtube" && platforms.data && !platforms.data.youtube_connected ? (
              <Alert tone="amber" title="YouTube chat is unavailable">
                Connect a YouTube account in Settings with the <code>youtube.readonly</code> scope to monitor live chat.
                Automatic detection still works from audio and video signals without it.
              </Alert>
            ) : null}

            {effectivePlatform === "hls" ? (
              <Alert tone="sky" title="Direct HLS has no chat">
                Generic manifests expose no chat feed, so detection uses audio peaks, voice activity and on-screen motion
                instead. Capture and manual clips work normally.
              </Alert>
            ) : null}

            <div className="flex flex-wrap items-center gap-3 pt-1">
              <Button
                variant="primary"
                loading={connect.isPending}
                disabled={!canConnect}
                icon={<Radio className="h-4 w-4" />}
                onClick={() => connect.mutate()}
              >
                Connect &amp; start monitoring
              </Button>
              <span className="text-[11px] leading-relaxed text-zinc-500">
                Only public streams and manifests you are authorized to process. DRM, private and members-only streams
                are not bypassed.
              </span>
            </div>
          </div>
        </Card>

        <div className="space-y-5">
          <Card className="p-5">
            <SectionHeader title="Platform capabilities" description="Checked against the running backend." />
            <div className="mt-4 space-y-2.5">
              {platforms.isLoading ? (
                <>
                  <Skeleton className="h-12 w-full" />
                  <Skeleton className="h-12 w-full" />
                  <Skeleton className="h-12 w-full" />
                </>
              ) : platforms.isError ? (
                <Alert tone="rose" title="Backend unreachable">
                  {errorMessage(platforms.error)}
                </Alert>
              ) : (
                (platforms.data?.items ?? []).map((item) => (
                  <div
                    key={item.id}
                    className={cn(
                      "flex items-start justify-between gap-3 rounded-xl border border-white/[0.07] bg-ink-950/40 p-3",
                      effectivePlatform === item.id && "border-violet-500/30 bg-violet-500/[0.06]",
                    )}
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-sm font-medium text-zinc-200">
                        {item.id === "twitch" ? (
                          <Tv className="h-4 w-4 text-zinc-400" />
                        ) : item.id === "youtube" ? (
                          <Video className="h-4 w-4 text-zinc-400" />
                        ) : (
                          <Waves className="h-4 w-4 text-zinc-400" />
                        )}
                        {item.label}
                      </div>
                      <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">{item.note}</p>
                    </div>
                    <div className="flex shrink-0 flex-col items-end gap-1">
                      <Badge tone={item.available ? "emerald" : "rose"} dot>
                        {item.available ? "ready" : "unavailable"}
                      </Badge>
                      <Badge tone={item.chat_available ? "sky" : "slate"}>
                        {item.chat_available ? "chat" : "no chat"}
                      </Badge>
                    </div>
                  </div>
                ))
              )}
            </div>
            {platforms.data ? (
              <div className="mt-4 grid grid-cols-2 gap-2 text-[11px] text-zinc-500">
                <div className="flex items-center justify-between rounded-lg bg-white/[0.03] px-2.5 py-2">
                  <span>FFmpeg</span>
                  <span className={platforms.data.ffmpeg ? "text-emerald-300" : "text-rose-300"}>
                    {platforms.data.ffmpeg ? "ready" : "missing"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-lg bg-white/[0.03] px-2.5 py-2">
                  <span>FFprobe</span>
                  <span className={platforms.data.ffprobe ? "text-emerald-300" : "text-rose-300"}>
                    {platforms.data.ffprobe ? "ready" : "missing"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-lg bg-white/[0.03] px-2.5 py-2">
                  <span>YouTube chat</span>
                  <span className={platforms.data.youtube_connected ? "text-emerald-300" : "text-amber-300"}>
                    {platforms.data.youtube_connected ? "connected" : "account needed"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-lg bg-white/[0.03] px-2.5 py-2">
                  <span>Max sessions</span>
                  <span className="text-zinc-300">{platforms.data.max_sessions}</span>
                </div>
              </div>
            ) : null}
            {(platforms.data?.notes ?? []).length ? (
              <ul className="mt-4 space-y-1.5 border-t border-white/[0.07] pt-3 text-[11px] leading-relaxed text-zinc-500">
                {platforms.data?.notes.map((note) => (
                  <li key={note} className="flex gap-2">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-violet-400/70" aria-hidden />
                    {note}
                  </li>
                ))}
              </ul>
            ) : null}
          </Card>

          <Card className="p-5">
            <SectionHeader title="How capture works" />
            <ol className="mt-4 space-y-3 text-[12px] leading-relaxed text-zinc-400">
              {[
                "The backend resolves the live HLS manifest and starts FFmpeg segment capture.",
                "Chat, audio peaks, voice activity and visual motion are scored together every two seconds.",
                "A qualifying moment waits for its reaction footage, then slices the rolling buffer.",
                "Each clip gets a hidden project so the existing editor, captions, render and publish paths apply.",
              ].map((step, index) => (
                <li key={step} className="flex gap-3">
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-violet-500/25 bg-violet-500/10 font-mono text-[10px] text-violet-300">
                    {index + 1}
                  </span>
                  {step}
                </li>
              ))}
            </ol>
            <Alert tone="sky" className="mt-4" title="Stopping never deletes clips">
              Pause keeps capture and chat alive while auto-clipping is paused. Stop or Disconnect ends capture; every
              generated clip stays downloadable, editable and publishable.
            </Alert>
          </Card>
        </div>
      </div>

      <section className="space-y-4">
        <SectionHeader
          title="Active sessions"
          description="Capture continues on the backend even when this page is closed."
          actions={
            <Link to="/live-clips" className="text-xs font-medium text-violet-300 hover:text-violet-200">
              Open Live Clips
            </Link>
          }
        />
        {sessions.isLoading ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            <Skeleton className="h-64 w-full" />
            <Skeleton className="h-64 w-full" />
            <Skeleton className="h-64 w-full" />
          </div>
        ) : activeSessions.length ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {activeSessions.map((session) => (
              <SessionCard key={session.id} session={session} />
            ))}
          </div>
        ) : (
          <EmptyState
            icon={<Activity className="h-5 w-5" />}
            title="No live sessions"
            description="Connect a stream above to start buffering and monitoring chat."
          />
        )}
      </section>

      {recentSessions.length ? (
        <section className="space-y-4">
          <SectionHeader title="Recent sessions" description="Ended streams keep their clips in Live Clips." />
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {recentSessions.map((session) => (
              <SessionCard key={session.id} session={session} />
            ))}
          </div>
        </section>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-600">
        <Sparkles className="h-3.5 w-3.5" />
        ChatPulse combines chat velocity, reaction keywords, participants and emotes with audio, voice and visual
        signals. Chat is optional — media-only streams are detected automatically.
        <Link to="/live-clips" className="inline-flex items-center gap-1 text-violet-400 hover:text-violet-300">
          Browse clips <ExternalLink className="h-3 w-3" />
        </Link>
      </div>
    </div>
  );
}
