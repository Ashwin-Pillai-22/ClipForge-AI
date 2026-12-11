import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  BarChart3,
  Clock,
  ExternalLink,
  Film,
  Gauge,
  MessageSquare,
  Pause,
  Play,
  Radio,
  RotateCcw,
  Scissors,
  Settings2,
  Square,
  Unplug,
  Users,
  Zap,
} from "lucide-react";
import { api, fileUrl } from "../lib/api";
import { errorMessage } from "../lib/errors";
import { cn, formatDuration, formatScore, relativeTime, truncate } from "../lib/format";
import {
  MANUAL_CLIP_DURATIONS,
  SENSITIVITY_LEVELS,
  SENSITIVITY_LEVEL_HINTS,
  SENSITIVITY_LEVEL_LABELS,
  formatOffset,
  liveScoreLabel,
  liveSessionTitle,
  messagesPerSecond,
  potentialLabel,
  potentialTone,
  resolveLiveConfig,
  resolveSensitivityLevel,
} from "../lib/live";
import { useLiveDashboard } from "../lib/queries";
import {
  LIVE_BUFFER_STATE,
  LIVE_CHAT_STATUS,
  LIVE_CLIP_STATUS,
  LIVE_MOMENT_STATUS,
  LIVE_SESSION_STATUS,
  isLiveSessionActive,
  liveScoreTone,
} from "../lib/status";
import type { LiveClip, LiveConfig, LiveMoment } from "../lib/types";
import { useToast } from "../components/Toasts";
import { LiveChatChart } from "../components/live/LiveChatChart";
import { LivePreview } from "../components/live/LivePreview";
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
  SectionHeader,
  SegmentedControl,
  Skeleton,
  Slider,
  Toggle,
} from "../components/ui";

function Stat({
  icon,
  label,
  value,
  hint,
  tone,
}: {
  icon: ReactNode;
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "emerald" | "amber" | "rose" | "violet" | "sky";
}) {
  return (
    <div className="rounded-xl border border-white/[0.07] bg-ink-950/40 p-3">
      <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
        {icon}
        {label}
      </div>
      <div
        className={cn(
          "mt-1.5 font-display text-lg font-semibold tabular-nums text-white",
          tone === "emerald" && "text-emerald-300",
          tone === "amber" && "text-amber-300",
          tone === "rose" && "text-rose-300",
          tone === "violet" && "text-violet-300",
          tone === "sky" && "text-sky-300",
        )}
      >
        {value}
      </div>
      {hint ? <div className="mt-0.5 text-[10px] text-zinc-600">{hint}</div> : null}
    </div>
  );
}

function formatLatency(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(1)} s`;
}

function ClipRow({ clip }: { clip: LiveClip }) {
  const status = LIVE_CLIP_STATUS[clip.status as keyof typeof LIVE_CLIP_STATUS] ?? LIVE_CLIP_STATUS.PROCESSING;
  return (
    <div className="flex items-center gap-3 rounded-xl border border-white/[0.07] bg-ink-950/40 p-2.5">
      <div className="relative h-14 w-24 shrink-0 overflow-hidden rounded-lg bg-ink-800">
        {clip.thumbnail_url ? (
          <img src={fileUrl(clip.thumbnail_url)} alt="" className="h-full w-full object-cover" loading="lazy" />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-zinc-600">
            <Film className="h-4 w-4" />
          </div>
        )}
        <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1 py-0.5 text-[9px] font-medium text-zinc-200">
          {formatDuration(clip.duration)}
        </span>
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-xs font-medium text-zinc-200">{truncate(clip.title, 64)}</div>
        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-zinc-500">
          <Badge tone={liveScoreTone(clip.viral_score)}>{formatScore(clip.viral_score)}</Badge>
          {potentialLabel(clip.potential) ? (
            <Badge tone={potentialTone(clip.potential)}>{potentialLabel(clip.potential)}</Badge>
          ) : null}
          <Badge tone={status.tone}>{status.label}</Badge>
          <span>{formatOffset(clip.start_offset)}</span>
          <span aria-hidden>·</span>
          <span>{clip.mode === "auto" ? "auto" : "manual"}</span>
        </div>
      </div>
      <Link to={`/live-clips?session=${clip.session_id}`} aria-label="Open in Live Clips">
        <Button size="sm" variant="ghost" icon={<ExternalLink className="h-3.5 w-3.5" />}>
          Open
        </Button>
      </Link>
    </div>
  );
}

function MomentRow({
  moment,
  canClip,
  busy,
  onClip,
}: {
  moment: LiveMoment;
  canClip: boolean;
  busy: boolean;
  onClip: () => void;
}) {
  const status = LIVE_MOMENT_STATUS[moment.status as keyof typeof LIVE_MOMENT_STATUS] ?? LIVE_MOMENT_STATUS.DETECTED;
  const keywords = moment.keywords_json ?? [];
  const inFlight = moment.status === "PENDING" || moment.status === "PROCESSING";
  const signals = moment.signals_json ?? {};
  const review = (signals.review ?? {}) as Record<string, unknown>;
  const reviewReasons = Array.isArray(review.reasons) ? review.reasons.map(String) : [];
  const peakAt = typeof signals.peak_at === "number" ? signals.peak_at : null;
  const chatQuality = typeof signals.chat_quality === "number" ? signals.chat_quality : null;
  return (
    <div className="rounded-xl border border-white/[0.07] bg-ink-950/40 p-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={liveScoreTone(moment.score)}>{formatScore(moment.score)}</Badge>
            {potentialLabel(moment.potential) ? (
              <Badge tone={potentialTone(moment.potential)}>{potentialLabel(moment.potential)}</Badge>
            ) : null}
            <span className="font-mono text-[11px] text-zinc-400">{formatOffset(moment.at)}</span>
            <Badge tone={status.tone}>{status.label}</Badge>
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-zinc-400">
            {moment.reason || "Chat and media signals spiked together."}
          </p>
          {moment.error ? (
            <p className="mt-1 text-[11px] leading-relaxed text-amber-300/80">{moment.error}</p>
          ) : null}
          {review.summary ? (
            <p className="mt-1 text-[10px] text-zinc-500">
              Review: <span className="text-zinc-300">{String(review.summary)}</span>
            </p>
          ) : null}
          {reviewReasons.length ? (
            <div className="mt-1 flex flex-wrap gap-1">
              {reviewReasons.map((reason) => (
                <span key={reason} className="rounded bg-rose-400/10 px-1.5 py-0.5 text-[9px] text-rose-300">
                  {reason.replaceAll("_", " ")}
                </span>
              ))}
            </div>
          ) : null}
          {peakAt !== null || chatQuality !== null ? (
            <div className="mt-1 flex flex-wrap gap-2 text-[9px] text-zinc-600">
              {peakAt !== null ? <span>peak {formatOffset(peakAt)}</span> : null}
              {chatQuality !== null ? <span>chat quality {chatQuality.toFixed(0)}</span> : null}
              {typeof signals.top_author_share === "number" ? (
                <span>top author {(signals.top_author_share * 100).toFixed(0)}%</span>
              ) : null}
            </div>
          ) : null}
          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10px] text-zinc-600">
            <span>{moment.message_count} messages</span>
            <span aria-hidden>·</span>
            <span>{moment.participant_count} chatters</span>
            {keywords.slice(0, 4).map((keyword) => (
              <span key={keyword} className="rounded bg-white/[0.05] px-1.5 py-0.5 text-zinc-400">
                {keyword}
              </span>
            ))}
          </div>
        </div>
        <div className="shrink-0">
          {moment.live_clip_id ? (
            <Link to={`/live-clips?session=${moment.session_id}`}>
              <Button size="sm" variant="secondary" icon={<ExternalLink className="h-3.5 w-3.5" />}>
                Clip
              </Button>
            </Link>
          ) : (
            <Button
              size="sm"
              variant="secondary"
              loading={busy || inFlight}
              disabled={!canClip || busy || inFlight}
              icon={<Scissors className="h-3.5 w-3.5" />}
              onClick={onClip}
              title={
                inFlight
                  ? "This moment is already being clipped automatically"
                  : canClip
                    ? "Capture this moment"
                    : "Reconnect the stream to capture moments"
              }
            >
              Clip
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

export function LiveDashboardPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const toast = useToast();
  const queryClient = useQueryClient();
  const dashboard = useLiveDashboard(sessionId);

  const session = dashboard.data?.session;
  const [config, setConfig] = useState<LiveConfig | null>(null);
  const [customDuration, setCustomDuration] = useState("50");
  const [confirmAction, setConfirmAction] = useState<"stop" | "disconnect" | null>(null);

  useEffect(() => {
    if (session && !config) setConfig(resolveLiveConfig(session));
  }, [session, config]);

  useEffect(() => {
    setConfig(null);
    setCustomDuration("50");
  }, [sessionId]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["live-dashboard", sessionId ?? "none"] });
    void queryClient.invalidateQueries({ queryKey: ["live-session", sessionId ?? "none"] });
    void queryClient.invalidateQueries({ queryKey: ["live-sessions"] });
    void queryClient.invalidateQueries({ queryKey: ["live-clips"] });
  };

  const action = useMutation({
    mutationFn: (kind: "pause" | "resume" | "stop" | "disconnect" | "reconnect") => {
      const id = sessionId as string;
      switch (kind) {
        case "pause":
          return api.pauseLiveSession(id);
        case "resume":
          return api.resumeLiveSession(id);
        case "stop":
          return api.stopLiveSession(id);
        case "disconnect":
          return api.disconnectLiveSession(id);
        default:
          return api.reconnectLiveSession(id);
      }
    },
    onSuccess: (result) => {
      const labels: Record<string, string> = {
        PAUSED: "Auto-clipping paused",
        CONNECTED: "Session resumed",
        STOPPED: "Capture stopped",
        DISCONNECTED: "Session disconnected",
        RECONNECTING: "Reconnecting to the stream",
      };
      toast.success(labels[result.status] ?? "Session updated", "Saved clips are always kept.");
      setConfirmAction(null);
      invalidate();
    },
    onError: (error) => toast.error("Could not update the session", errorMessage(error)),
  });

  const saveSettings = useMutation({
    mutationFn: (next: LiveConfig) => api.updateLiveSession(sessionId as string, { config: next }),
    onSuccess: (result) => {
      toast.success("Detection settings saved", "New spikes use these thresholds immediately.");
      setConfig(resolveLiveConfig(result));
      invalidate();
    },
    onError: (error) => toast.error("Could not save settings", errorMessage(error)),
  });

  const manualClip = useMutation({
    mutationFn: (duration: number) => api.createManualLiveClip(sessionId as string, { duration_sec: duration }),
    onSuccess: (clip) => {
      toast.success("Clip captured", `${formatDuration(clip.duration)} saved to Live Clips.`);
      invalidate();
    },
    onError: (error) => toast.error("Could not capture clip", errorMessage(error)),
  });

  const momentClip = useMutation({
    mutationFn: (momentId: string) => api.clipLiveMoment(sessionId as string, momentId),
    onSuccess: () => {
      toast.success("Moment clipped", "Preparing the clip in the background.");
      invalidate();
    },
    onError: (error) => toast.error("Could not clip this moment", errorMessage(error)),
  });

  const stats = session?.stats_json ?? {};
  const chatSeries = dashboard.data?.chat_series ?? [];
  const moments = dashboard.data?.moments ?? [];
  const clips = dashboard.data?.clips ?? [];
  const events = dashboard.data?.recent_events ?? [];
  const status = session?.status ?? "CONNECTING";
  const meta = LIVE_SESSION_STATUS[status as keyof typeof LIVE_SESSION_STATUS] ?? LIVE_SESSION_STATUS.CONNECTING;
  const chatMeta =
    LIVE_CHAT_STATUS[(session?.chat_status ?? "PENDING") as keyof typeof LIVE_CHAT_STATUS] ?? LIVE_CHAT_STATUS.PENDING;
  const active = isLiveSessionActive(status);
  const capturing = status === "CONNECTED" || status === "RECONNECTING";
  const bufferSeconds = typeof stats.buffer_seconds === "number" ? stats.buffer_seconds : 0;
  const bufferTarget = typeof stats.target_seconds === "number" ? stats.target_seconds : (config?.buffer_seconds ?? 120);
  const bufferState = typeof stats.buffer_state === "string" ? stats.buffer_state : capturing ? "filling" : "initializing";
  const bufferMeta = LIVE_BUFFER_STATE[bufferState as keyof typeof LIVE_BUFFER_STATE] ?? LIVE_BUFFER_STATE.initializing;
  const bufferProgress =
    typeof stats.progress === "number" ? Math.round(stats.progress * 100) : Math.min(100, Math.round((bufferSeconds / Math.max(1, bufferTarget)) * 100));
  const currentScore = typeof stats.current_score === "number" ? stats.current_score : 0;
  const peakScore = typeof stats.peak_score === "number" ? stats.peak_score : 0;
  const spikeCount = typeof stats.spike_count === "number" ? stats.spike_count : 0;
  const totalMessages = typeof stats.total_messages === "number" ? stats.total_messages : 0;
  const uniqueParticipants = typeof stats.unique_participants === "number" ? stats.unique_participants : 0;
  const chatAvailable = session?.chat_available ?? false;
  const clipCount = typeof stats.clip_count === "number" ? stats.clip_count : clips.length;
  const lastMomentToClip = stats.last_moment_to_clip_ms;
  const avgMomentToClip = stats.avg_moment_to_clip_ms;
  const lastTranscription = stats.last_transcription_ms;
  const clipQueueDepth = typeof stats.clip_queue_depth === "number" ? stats.clip_queue_depth : 0;
  const clipQueueDropped = typeof stats.clip_queue_dropped === "number" ? stats.clip_queue_dropped : 0;
  const transcriptCacheHits =
    typeof stats.transcript_cache_hits === "number" ? stats.transcript_cache_hits : 0;

  const threshold = config?.min_viral_score ?? 65;
  const customValue = Number(customDuration);
  // The backend clamps to whatever is actually buffered, so the input only
  // needs to be a sane positive duration. Requiring it to fit the full 120s
  // buffer is what previously blocked valid clips.
  const customValid = Number.isFinite(customValue) && customValue >= 5 && customValue <= 600;

  const scoreLabel = useMemo(() => liveScoreLabel(currentScore), [currentScore]);

  if (dashboard.isLoading) {
    return (
      <div className="space-y-5">
        <Skeleton className="h-20 w-full" />
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(320px,1fr)]">
          <Skeleton className="h-[360px] w-full" />
          <Skeleton className="h-[360px] w-full" />
        </div>
        <Skeleton className="h-48 w-full" />
      </div>
    );
  }

  if (dashboard.isError || !session) {
    return (
      <div className="space-y-5">
        <Link to="/live" className="inline-flex items-center gap-1.5 text-xs font-medium text-violet-300 hover:text-violet-200">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to live sessions
        </Link>
        <Alert tone="rose" title="This live session could not be loaded">
          {errorMessage(dashboard.error)}
        </Alert>
        <EmptyState
          icon={<Radio className="h-5 w-5" />}
          title="Session unavailable"
          description="It may have been removed. Open the live page to start a new capture."
          action={
            <Link to="/live">
              <Button variant="primary">Clip from live</Button>
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <Link to="/live" className="inline-flex items-center gap-1.5 text-xs font-medium text-violet-300 hover:text-violet-200">
          <ArrowLeft className="h-3.5 w-3.5" /> All live sessions
        </Link>
        <PageHeader
          eyebrow={`${session.platform === "youtube" ? "YouTube Live" : session.platform === "twitch" ? "Twitch" : "Direct HLS"}${session.active ? " · capturing" : " · ended"}`}
          title={truncate(liveSessionTitle(session), 90)}
          description={
            session.active
              ? "Capture, chat monitoring and media-signal detection run on the backend. You can close this tab without interrupting the stream."
              : "Capture has ended. Every generated clip is still available in the Live Clips library."
          }
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {status === "CONNECTED" ? (
                <Button
                  variant="secondary"
                  size="sm"
                  loading={action.isPending && action.variables === "pause"}
                  icon={<Pause className="h-3.5 w-3.5" />}
                  onClick={() => action.mutate("pause")}
                >
                  Pause
                </Button>
              ) : null}
              {status === "PAUSED" ? (
                <Button
                  variant="primary"
                  size="sm"
                  loading={action.isPending && action.variables === "resume"}
                  icon={<Play className="h-3.5 w-3.5" />}
                  onClick={() => action.mutate("resume")}
                >
                  Resume
                </Button>
              ) : null}
              {active ? (
                <>
                  <Button
                    variant="danger"
                    size="sm"
                    icon={<Square className="h-3.5 w-3.5" />}
                    onClick={() => setConfirmAction("stop")}
                  >
                    Stop
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={<Unplug className="h-3.5 w-3.5" />}
                    onClick={() => setConfirmAction("disconnect")}
                  >
                    Disconnect
                  </Button>
                </>
              ) : (
                <Button
                  variant="primary"
                  size="sm"
                  loading={action.isPending && action.variables === "reconnect"}
                  icon={<RotateCcw className="h-3.5 w-3.5" />}
                  onClick={() => action.mutate("reconnect")}
                >
                  Reconnect
                </Button>
              )}
              <Link to={`/live-clips?session=${session.id}`}>
                <Button variant="secondary" size="sm" icon={<Film className="h-3.5 w-3.5" />}>
                  {clipCount} clip{clipCount === 1 ? "" : "s"}
                </Button>
              </Link>
            </div>
          }
        >
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={meta.tone} dot>
              {meta.label}
            </Badge>
            <Badge tone={chatMeta.tone} dot>
              {chatMeta.label}
            </Badge>
            <span className="text-[11px] text-zinc-500">
              Started {relativeTime(session.started_at ?? session.created_at)} · {formatDuration(session.duration)} captured
            </span>
          </div>
        </PageHeader>
      </div>

      {session.error ? (
        <Alert tone={status === "FAILED" ? "rose" : "amber"} title="Capture error">
          {session.error}
          {session.hint ? <div className="mt-1 text-xs opacity-80">{session.hint}</div> : null}
        </Alert>
      ) : null}

      {!session.chat_available ? (
        <Alert tone="sky" title={session.chat_note || "No chat feed for this stream"}>
          Automatic detection still runs on audio peaks, voice activity and visual motion from the captured segments.
          Manual clipping and the existing editor, captions, rendering and publishing remain available.
        </Alert>
      ) : session.chat_status === "UNAVAILABLE" || session.chat_status === "ERROR" ? (
        <Alert tone="amber" title="Chat feed interrupted">
          {session.chat_error || "Chat monitoring stopped, so chat signals are missing."} Detection continues from audio
          and visual signals while capture is running.
        </Alert>
      ) : null}

      {chatAvailable && active && !session.chat_error && totalMessages === 0 &&
      (session.chat_status === "CONNECTED" || session.chat_status === "RECEIVING") ? (
        <Alert tone="sky" title="Chat is connected but quiet">
          The chat feed is live but quiet. Small or followers-only channels can be silent — audio and visual signals
          still drive detection in the meantime.
        </Alert>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.7fr)_minmax(320px,1fr)]">
        <div className="space-y-5">
          <Card className="overflow-hidden">
            <LivePreview session={session} />
            <div className="grid grid-cols-2 gap-2 p-3 sm:grid-cols-4">
              <Stat icon={<Clock className="h-3 w-3" />} label="Duration" value={formatDuration(session.duration)} />
              <Stat
                icon={<MessageSquare className="h-3 w-3" />}
                label="Msg/sec"
                value={messagesPerSecond(stats).toFixed(2)}
                hint={`${totalMessages} total`}
              />
              <Stat icon={<Users className="h-3 w-3" />} label="Chatters" value={uniqueParticipants} hint="unique participants" />
              <Stat
                icon={<Gauge className="h-3 w-3" />}
                label="Score"
                value={formatScore(currentScore)}
                hint={`${scoreLabel} · peak ${formatScore(peakScore)}`}
                tone={currentScore >= threshold ? "rose" : "sky"}
              />
            </div>
            <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Stat
                icon={<Zap className="h-3 w-3" />}
                label="Moment → clip"
                value={formatLatency(lastMomentToClip)}
                hint={`avg ${formatLatency(avgMomentToClip)}`}
                tone="emerald"
              />
              <Stat
                icon={<Clock className="h-3 w-3" />}
                label="Transcribe"
                value={formatLatency(lastTranscription)}
                hint="last live clip"
              />
              <Stat
                icon={<BarChart3 className="h-3 w-3" />}
                label="Clip queue"
                value={`${clipQueueDepth}`}
                hint={`${clipQueueDropped} dropped`}
              />
              <Stat
                icon={<Film className="h-3 w-3" />}
                label="ASR cache"
                value={`${transcriptCacheHits}`}
                hint="recent transcript hits"
              />
            </div>
          </Card>

          <Card className="p-5">
            <SectionHeader
              title="Chat activity"
              description="Two-second buckets. Highlighted bars cleared the viral threshold."
              actions={
                <Badge tone={currentScore >= threshold ? "rose" : "slate"} dot>
                  {formatScore(currentScore)} now
                </Badge>
              }
            />
            <LiveChatChart
              series={chatSeries}
              threshold={threshold}
              className="mt-4"
              emptyLabel={
                chatAvailable
                  ? totalMessages === 0
                    ? "Chat connected — waiting for messages"
                    : "Waiting for chat messages"
                  : "No chat feed — detection uses media signals"
              }
            />
            <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Stat icon={<Zap className="h-3 w-3" />} label="Spikes" value={spikeCount} />
              <Stat icon={<Scissors className="h-3 w-3" />} label="Clips" value={clipCount} />
              <Stat
                icon={<BarChart3 className="h-3 w-3" />}
                label="Buffer"
                value={`${Math.round(bufferSeconds)}s`}
                hint={`${bufferMeta.label.toLowerCase()} · target ${bufferTarget}s`}
              />
              <Stat
                icon={<Radio className="h-3 w-3" />}
                label="Segments"
                value={typeof stats.complete_segments === "number" ? stats.complete_segments : "—"}
                hint={stats.transcode ? "H.264 transcode" : "copy"}
              />
            </div>
            <div className="mt-3">
              <ProgressBar
                value={bufferProgress}
                tone={bufferState === "ready" ? "emerald" : bufferState === "error" ? "rose" : "amber"}
                height="h-1.5"
              />
              <div className="mt-1 flex justify-between text-[10px] text-zinc-600">
                <span>Rolling buffer {Math.round(bufferSeconds)}s</span>
                <span>
                  {bufferMeta.label}
                  {bufferState === "ready" ? " — enough footage for accurate clips" : ""}
                  {typeof stats.stalled_for === "number" && stats.stalled_for > 5 ? ` · no new footage for ${Math.round(stats.stalled_for)}s` : ""}
                </span>
              </div>
            </div>
          </Card>

          <Card className="p-5">
            <SectionHeader
              title="Detected moments"
              description="Multi-signal ChatPulse spikes. Clip a moment while capture is running."
            />
            <div className="mt-4 space-y-2">
              {moments.length ? (
                moments.map((moment) => (
                  <MomentRow
                    key={moment.id}
                    moment={moment}
                    canClip={capturing}
                    busy={momentClip.isPending && momentClip.variables === moment.id}
                    onClip={() => momentClip.mutate(moment.id)}
                  />
                ))
              ) : (
                <EmptyState
                  icon={<Zap className="h-5 w-5" />}
                  title="No spikes detected yet"
                  description={
                    chatAvailable
                      ? "ChatPulse needs a score spike plus supporting chat or media signals. Raise sensitivity to catch smaller moments."
                      : "Waiting for audio peaks, voice activity or on-screen motion. Raise sensitivity to catch quieter moments."
                  }
                />
              )}
            </div>
          </Card>

          <Card className="p-5">
            <SectionHeader title="Recent clips" description="Newest captures from this stream." />
            <div className="mt-4 space-y-2">
              {clips.length ? (
                clips.slice(0, 8).map((clip) => <ClipRow key={clip.id} clip={clip} />)
              ) : (
                <EmptyState
                  icon={<Film className="h-5 w-5" />}
                  title="No clips yet"
                  description="Clips appear here as soon as a moment clears the detection thresholds or you capture one manually."
                />
              )}
            </div>
            {clips.length ? (
              <div className="mt-3 text-right">
                <Link to={`/live-clips?session=${session.id}`} className="text-xs font-medium text-violet-300 hover:text-violet-200">
                  Open all {clipCount} clips
                </Link>
              </div>
            ) : null}
          </Card>
        </div>

        <div className="space-y-5">
          <Card className="p-5">
            <SectionHeader
              title="Manual clip"
              description={
                capturing
                  ? "Capture the last N seconds of buffered footage. Requests longer than the buffer use whatever is usable."
                  : "Reconnect the stream to capture buffered footage."
              }
            />
            <div className="mt-4 grid grid-cols-2 gap-2">
              {MANUAL_CLIP_DURATIONS.map((duration) => (
                <Button
                  key={duration}
                  variant="secondary"
                  size="sm"
                  loading={manualClip.isPending && manualClip.variables === duration}
                  disabled={!capturing || manualClip.isPending}
                  onClick={() => manualClip.mutate(duration)}
                >
                  Last {duration}s
                </Button>
              ))}
            </div>
            <div className="mt-3 flex items-end gap-2">
              <Field
                label="Custom duration"
                hint={`5–600s · ${Math.round(bufferSeconds)}s usable now`}
                className="flex-1"
              >
                <Input
                  type="number"
                  min={5}
                  max={600}
                  step={1}
                  value={customDuration}
                  onChange={(event) => setCustomDuration(event.target.value)}
                />
              </Field>
              <Button
                variant="primary"
                loading={manualClip.isPending && manualClip.variables === customValue}
                disabled={!capturing || !customValid || manualClip.isPending}
                icon={<Scissors className="h-4 w-4" />}
                onClick={() => manualClip.mutate(customValue)}
              >
                Clip
              </Button>
            </div>
            <p className="mt-3 text-[11px] leading-relaxed text-zinc-500">
              Manual clips end at the newest complete segment. If you request more than is buffered, the available
              footage is saved instead. Overlapping an existing clip is rejected instead of silently duplicating footage.
            </p>
          </Card>

          <Card className="p-5">
            <SectionHeader
              title="Auto-clipping"
              description="Applied immediately when saved. Pausing keeps capture and chat alive."
              actions={
                <Badge tone={config?.auto_clip && capturing ? "emerald" : "slate"} dot>
                  {config?.auto_clip ? (capturing ? "armed" : "paused") : "off"}
                </Badge>
              }
            />
            {config ? (
              <div className="mt-4 space-y-4">
                <Toggle
                  checked={config.auto_clip}
                  onChange={(checked) => setConfig({ ...config, auto_clip: checked })}
                  label="Auto-clip detected moments"
                  description="When off, detected moments are listed but not captured automatically."
                />
                <Field label="Detection sensitivity" hint={SENSITIVITY_LEVEL_HINTS[resolveSensitivityLevel(config)]}>
                  <SegmentedControl
                    className="w-full"
                    value={resolveSensitivityLevel(config)}
                    options={SENSITIVITY_LEVELS.map((level) => ({
                      value: level,
                      label: SENSITIVITY_LEVEL_LABELS[level],
                    }))}
                    onChange={(level) => setConfig({ ...config, sensitivity_level: level })}
                  />
                </Field>
                <Slider
                  label="Pre-event"
                  value={config.pre_event_sec}
                  min={5}
                  max={120}
                  step={5}
                  onChange={(value) => setConfig({ ...config, pre_event_sec: value })}
                  valueLabel={`${config.pre_event_sec}s`}
                />
                <Slider
                  label="Post-event"
                  value={config.post_event_sec}
                  min={2}
                  max={60}
                  step={1}
                  onChange={(value) => setConfig({ ...config, post_event_sec: value })}
                  valueLabel={`${config.post_event_sec}s`}
                />
                <Slider
                  label="Minimum score"
                  value={config.min_viral_score}
                  min={20}
                  max={95}
                  step={1}
                  onChange={(value) => setConfig({ ...config, min_viral_score: value })}
                  valueLabel={config.min_viral_score.toFixed(0)}
                />
                <Slider
                  label="Legacy numeric sensitivity"
                  value={config.sensitivity}
                  min={0}
                  max={1}
                  step={0.05}
                  onChange={(value) => setConfig({ ...config, sensitivity: value, sensitivity_level: undefined })}
                  valueLabel={config.sensitivity.toFixed(2)}
                  hint="Used only by older sessions. Changing it clears the level above."
                />
                <div className="grid grid-cols-2 gap-2 text-[11px] text-zinc-500">
                  <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                    Cooldown <span className="float-right text-zinc-300">{config.cooldown_sec}s</span>
                  </div>
                  <div className="rounded-lg bg-white/[0.03] px-2.5 py-2">
                    Merge <span className="float-right text-zinc-300">{config.merge_sec}s</span>
                  </div>
                </div>
                <Button
                  variant="secondary"
                  className="w-full"
                  loading={saveSettings.isPending}
                  icon={<Settings2 className="h-4 w-4" />}
                  onClick={() => saveSettings.mutate(config)}
                >
                  Save detection settings
                </Button>
              </div>
            ) : (
              <Skeleton className="mt-4 h-64 w-full" />
            )}
          </Card>

          <Card className="p-5">
            <SectionHeader title="Recent chat" description={chatAvailable ? "Latest persisted messages." : "No chat feed."} />
            <div className="mt-3 max-h-[380px] space-y-1.5 overflow-y-auto pr-1">
              {events.length ? (
                events
                  .slice()
                  .reverse()
                  .map((event) => (
                    <div key={event.id} className="rounded-lg bg-white/[0.025] px-2.5 py-2">
                      <div className="flex items-center justify-between gap-2 text-[10px] text-zinc-600">
                        <span className="truncate font-medium text-zinc-400">{event.author}</span>
                        <span className="shrink-0 font-mono">{formatOffset(event.at)}</span>
                      </div>
                      <p className="mt-0.5 break-words text-[11px] leading-relaxed text-zinc-300">{event.message}</p>
                    </div>
                  ))
              ) : (
                <p className="rounded-lg border border-dashed border-white/10 px-3 py-6 text-center text-[11px] text-zinc-500">
                  {chatAvailable ? "No messages captured yet." : "Chat is unavailable for this stream."}
                </p>
              )}
            </div>
          </Card>
        </div>
      </div>

      <Modal
        open={confirmAction !== null}
        onClose={() => setConfirmAction(null)}
        title={confirmAction === "stop" ? "Stop capturing?" : "Disconnect this stream?"}
        description={
          confirmAction === "stop"
            ? "FFmpeg capture and chat monitoring end. Every generated clip stays in Live Clips."
            : "The session is disconnected from the stream. Every generated clip stays in Live Clips."
        }
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmAction(null)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              loading={action.isPending}
              onClick={() => confirmAction && action.mutate(confirmAction)}
            >
              {confirmAction === "stop" ? "Stop capture" : "Disconnect"}
            </Button>
          </>
        }
      >
        <div className="space-y-2 text-sm text-zinc-400">
          <p>Saved clips remain downloadable, editable and publishable after the session ends.</p>
          <p className="text-xs text-zinc-500">
            {confirmAction === "stop"
              ? "Use Disconnect instead if the stream ended on its own and you want to reconnect later."
              : "Use Reconnect from the session dashboard when the stream is live again."}
          </p>
        </div>
      </Modal>
    </div>
  );
}
