import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { useMediaPlaying } from "./mediaPlayback";
import { isAutoProcessActive, isJobActive, isPublishActive } from "./status";
import type { AspectRatio, AutoProcessRun, Clip, Job, LiveClip, LiveDashboard, LiveSession, Project, PublishJob } from "./types";

export const queryKeys = {
  health: ["health"] as const,
  stats: ["stats"] as const,
  capabilities: ["capabilities"] as const,
  music: ["music"] as const,
  projects: (params: Record<string, unknown>) => ["projects", params] as const,
  project: (id: string) => ["project", id] as const,
  facecam: (projectId: string, aspectRatio: string, resolution: string) =>
    ["facecam", projectId, aspectRatio, resolution] as const,
  clips: (projectId: string, status?: string) => ["clips", projectId, status ?? "all"] as const,
  clip: (clipId: string) => ["clip", clipId] as const,
  transcript: (projectId: string) => ["transcript", projectId] as const,
  jobs: (params: Record<string, unknown>) => ["jobs", params] as const,
  job: (id: string) => ["job", id] as const,
  exports: (projectId?: string) => ["exports", projectId ?? "all"] as const,
  accounts: ["accounts"] as const,
  publishDefaults: (clipId: string) => ["publish-defaults", clipId] as const,
  publishJobs: (params: Record<string, unknown>) => ["publish-jobs", params] as const,
  publishJob: (id: string) => ["publish-job", id] as const,
  autoProcessRun: (runId: string) => ["auto-process-run", runId] as const,
  projectAutoProcessRun: (projectId: string) => ["auto-process-project", projectId] as const,
  autoProcessRuns: (projectId?: string) => ["auto-process-runs", projectId ?? "all"] as const,
  autoEditSettings: ["auto-edit-settings"] as const,
  livePlatforms: ["live-platforms"] as const,
  liveSessions: (limit: number) => ["live-sessions", limit] as const,
  liveSession: (sessionId: string) => ["live-session", sessionId] as const,
  liveDashboard: (sessionId: string) => ["live-dashboard", sessionId] as const,
  liveClips: (params: Record<string, unknown>) => ["live-clips", params] as const,
  liveClip: (liveClipId: string) => ["live-clip", liveClipId] as const,
};

export function useAutoEditSettings() {
  return useQuery({
    queryKey: queryKeys.autoEditSettings,
    queryFn: api.getAutoEditSettings,
    staleTime: 30_000,
  });
}

export function useHealth() {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: api.health,
    refetchInterval: mediaPlaying ? false : 15_000,
    retry: 1,
  });
}

export function useStats() {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.stats,
    queryFn: api.stats,
    refetchInterval: mediaPlaying ? false : 10_000,
  });
}

export function useCapabilities() {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.capabilities,
    queryFn: api.capabilities,
    staleTime: 30_000,
    refetchInterval: mediaPlaying ? false : 60_000,
  });
}

export function useMusic() {
  return useQuery({
    queryKey: queryKeys.music,
    queryFn: api.listMusic,
    staleTime: 15_000,
  });
}

export function useProjects(params: { status?: string; search?: string; limit?: number; offset?: number } = {}) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.projects(params),
    queryFn: () => api.listProjects(params),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return false;
          const hasActive = data.items.some((project) => project.latest_job && isJobActive(project.latest_job.status));
          return hasActive ? 4_000 : 20_000;
        },
  });
}

export function useProject(projectId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.project(projectId ?? "none"),
    queryFn: () => api.getProject(projectId as string),
    enabled: Boolean(projectId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const project = query.state.data as Project | undefined;
          if (!project) return false;
          if (project.latest_job && isJobActive(project.latest_job.status)) return 2_500;
          return 20_000;
        },
  });
}

export function useProjectFacecam(
  projectId: string | undefined,
  aspectRatio: AspectRatio,
  resolution: "720p" | "1080p" = "1080p",
  enabled = true,
) {
  return useQuery({
    queryKey: queryKeys.facecam(projectId ?? "none", aspectRatio, resolution),
    queryFn: () =>
      api.getProjectFacecam(projectId as string, {
        aspect_ratio: aspectRatio,
        resolution,
      }),
    enabled: Boolean(projectId) && enabled,
    staleTime: 60_000,
    retry: 1,
  });
}

export function useProjectClips(projectId: string | undefined, status?: string) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.clips(projectId ?? "none", status),
    queryFn: () => api.getProjectClips(projectId as string, status),
    enabled: Boolean(projectId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return false;
          return data.items.some((clip) => clip.status === "RENDERING") ? 3_000 : false;
        },
  });
}

export function useClip(clipId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.clip(clipId ?? "none"),
    queryFn: () => api.getClip(clipId as string),
    enabled: Boolean(clipId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const clip = query.state.data as Clip | undefined;
          return clip?.status === "RENDERING" || clip?.metadata_status === "GENERATING" ? 3_000 : false;
        },
  });
}

export function useTranscript(projectId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: queryKeys.transcript(projectId ?? "none"),
    queryFn: () => api.getTranscript(projectId as string),
    enabled: Boolean(projectId) && enabled,
    retry: false,
    staleTime: 60_000,
  });
}

export function useJobs(params: { project_id?: string; status?: string; limit?: number } = {}) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.jobs(params),
    queryFn: () => api.listJobs(params),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return false;
          return data.items.some((job) => isJobActive(job.status)) ? 2_000 : 15_000;
        },
  });
}

export function useJob(jobId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.job(jobId ?? "none"),
    queryFn: () => api.getJob(jobId as string),
    enabled: Boolean(jobId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const job = query.state.data as Job | undefined;
          if (!job) return false;
          return isJobActive(job.status) ? 1_500 : false;
        },
  });
}

export function useExports(projectId?: string) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.exports(projectId),
    queryFn: () => api.listExports(projectId),
    refetchInterval: mediaPlaying ? false : 15_000,
  });
}

/* -------------------------------------------------------------------------- */
/* Publishing                                                                  */
/* -------------------------------------------------------------------------- */

export function useAccounts() {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.accounts,
    queryFn: api.listAccounts,
    staleTime: 15_000,
    refetchInterval: mediaPlaying ? false : 60_000,
  });
}

export function usePublishDefaults(clipId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: queryKeys.publishDefaults(clipId ?? "none"),
    queryFn: () => api.getPublishDefaults(clipId as string),
    enabled: Boolean(clipId) && enabled,
    staleTime: 5_000,
  });
}

export function usePublishJobs(
  params: { clip_id?: string; project_id?: string; platform?: "youtube" | "instagram"; status?: string; limit?: number; offset?: number } = {},
) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.publishJobs(params),
    queryFn: () => api.listPublishJobs(params),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return 10_000;
          return data.items.some((job) => isPublishActive(job.status)) ? 1_500 : 20_000;
        },
  });
}

export function usePublishJob(jobId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.publishJob(jobId ?? "none"),
    queryFn: () => api.getPublishJob(jobId as string),
    enabled: Boolean(jobId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const job = query.state.data as PublishJob | undefined;
          if (!job) return false;
          return isPublishActive(job.status) ? 1_500 : false;
        },
  });
}

/* -------------------------------------------------------------------------- */
/* Auto process & publish                                                      */
/* -------------------------------------------------------------------------- */

export function useAutoProcessRun(runId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.autoProcessRun(runId ?? "none"),
    queryFn: () => api.getAutoProcessRun(runId as string),
    enabled: Boolean(runId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const run = query.state.data as AutoProcessRun | undefined;
          if (!run) return false;
          return isAutoProcessActive(run.status) ? 2_000 : false;
        },
  });
}

export function useProjectAutoProcessRun(projectId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.projectAutoProcessRun(projectId ?? "none"),
    queryFn: () => api.getProjectAutoProcessRun(projectId as string),
    enabled: Boolean(projectId),
    retry: false,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const run = query.state.data as AutoProcessRun | undefined;
          if (!run) return false;
          return isAutoProcessActive(run.status) ? 2_000 : false;
        },
  });
}

export function useAutoProcessRuns(projectId?: string, limit = 20) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.autoProcessRuns(projectId),
    queryFn: () => api.listAutoProcessRuns(projectId, limit),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return 10_000;
          return data.items.some((run) => isAutoProcessActive(run.status)) ? 2_000 : 20_000;
        },
  });
}

/* -------------------------------------------------------------------------- */
/* Live clipping                                                               */
/* -------------------------------------------------------------------------- */

export function useLivePlatforms() {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.livePlatforms,
    queryFn: api.getLivePlatforms,
    staleTime: 30_000,
    refetchInterval: mediaPlaying ? false : 60_000,
    retry: 1,
  });
}

export function useLiveSessions(limit = 50) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.liveSessions(limit),
    queryFn: () => api.listLiveSessions(limit),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return false;
          return data.items.some((session) => session.active) ? 3_000 : 20_000;
        },
  });
}

export function useLiveSession(sessionId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.liveSession(sessionId ?? "none"),
    queryFn: () => api.getLiveSession(sessionId as string),
    enabled: Boolean(sessionId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const session = query.state.data as LiveSession | undefined;
          return session?.active ? 2_500 : false;
        },
  });
}

export function useLiveDashboard(sessionId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.liveDashboard(sessionId ?? "none"),
    queryFn: () => api.getLiveDashboard(sessionId as string),
    enabled: Boolean(sessionId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data as LiveDashboard | undefined;
          if (!data) return false;
          return data.session.active ? 2_000 : 10_000;
        },
  });
}

export function useLiveClips(
  params: {
    platform?: string;
    session_id?: string;
    search?: string;
    min_score?: number;
    sort?: "recent" | "score" | "oldest";
    limit?: number;
    offset?: number;
  } = {},
) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.liveClips(params),
    queryFn: () => api.listLiveClips(params),
    placeholderData: (previous) => previous,
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const data = query.state.data;
          if (!data) return false;
          return data.items.some(
            (clip) =>
              clip.status === "PROCESSING" ||
              clip.render_status === "RENDERING" ||
              clip.clip_status === "RENDERING",
          )
            ? 3_000
            : 20_000;
        },
  });
}

export function useLiveClip(liveClipId: string | undefined) {
  const mediaPlaying = useMediaPlaying();
  return useQuery({
    queryKey: queryKeys.liveClip(liveClipId ?? "none"),
    queryFn: () => api.getLiveClip(liveClipId as string),
    enabled: Boolean(liveClipId),
    refetchInterval: mediaPlaying
      ? false
      : (query) => {
          const clip = query.state.data as LiveClip | undefined;
          if (!clip) return false;
          return clip.status === "PROCESSING" || clip.clip_status === "RENDERING" ? 2_500 : false;
        },
  });
}
