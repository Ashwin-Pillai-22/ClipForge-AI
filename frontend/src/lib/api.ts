import type {
  AccountsResponse,
  AnalysisSettings,
  AutoEditSettings,
  AutoEditSettingsUpdate,
  AutoProcessConfig,
  AutoProcessRun,
  AutoProcessRunList,
  Clip,
  ClipList,
  ClipStatusResponse,
  ClipUpdate,
  ConnectResponse,
  ExportItem,
  ExportList,
  FacecamSelectionUpdate,
  FacecamState,
  Health,
  Job,
  JobCreateResponse,
  JobList,
  LiveClip,
  LiveClipList,
  LiveDashboard,
  LiveEvent,
  LiveMoment,
  LivePlatforms,
  LiveSession,
  LiveSessionCreate,
  LiveSessionList,
  LiveSessionUpdate,
  ManualLiveClipRequest,
  ClipLiveMomentRequest,
  MetadataPlatform,
  MetadataResponse,
  MetadataUpdate,
  MoodId,
  MusicTrack,
  Project,
  ProjectList,
  PublishDefaults,
  PublishJob,
  PublishList,
  PublishRequest,
  PublishResponse,
  RenderSettings,
  SocialPlatform,
  Stats,
  SystemCapabilities,
  Transcript,
} from "./types";

// The Vite dev server proxies /api to the FastAPI backend, so an empty base
// keeps the browser on the same origin. Set VITE_API_BASE_URL for split deploys.
const API_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ?? "";

export class ApiError extends Error {
  status: number;
  code: string;
  hint: string | null;
  detail: unknown;

  constructor(message: string, options: { status?: number; code?: string; hint?: string | null; detail?: unknown } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = options.status ?? 0;
    this.code = options.code ?? "NETWORK_ERROR";
    this.hint = options.hint ?? null;
    this.detail = options.detail ?? null;
  }
}

interface ErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    detail?: unknown;
    hint?: string | null;
  };
  detail?: unknown;
}

function parseError(status: number, body: unknown, fallback: string): ApiError {
  const envelope = (body ?? {}) as ErrorEnvelope;
  const message =
    envelope.error?.message ??
    (typeof body === "string" && body.trim() ? body.slice(0, 400) : fallback);
  return new ApiError(message, {
    status,
    code: envelope.error?.code ?? `HTTP_${status}`,
    hint: envelope.error?.hint ?? null,
    detail: envelope.error?.detail ?? envelope.detail ?? body,
  });
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
        ...(init.headers ?? {}),
      },
    });
  } catch (error) {
    throw new ApiError(
      "Could not reach the ClipForge backend. Is it running on port 8000?",
      { hint: "Start it with: cd backend && uvicorn app.main:app --reload --port 8000", detail: error },
    );
  }

  if (response.status === 204) return undefined as T;

  const contentType = response.headers.get("content-type") ?? "";
  const body: unknown = contentType.includes("application/json")
    ? await response.json().catch(() => null)
    : await response.text().catch(() => "");

  if (!response.ok) {
    throw parseError(response.status, body, `Request failed with HTTP ${response.status}.`);
  }
  return body as T;
}

export function fileUrl(path: string | null | undefined): string {
  if (!path) return "";
  if (/^https?:\/\//i.test(path)) return path;
  return `${API_BASE}${path}`;
}

export const api = {
  health: () => request<Health>("/health"),

  stats: () => request<Stats>("/api/stats"),

  listProjects: (params: { status?: string; search?: string; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.status) query.set("status", params.status);
    if (params.search) query.set("search", params.search);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const suffix = query.toString();
    return request<ProjectList>(`/api/projects${suffix ? `?${suffix}` : ""}`);
  },

  getProject: (projectId: string) => request<Project>(`/api/projects/${projectId}`),

  getProjectFacecam: (
    projectId: string,
    params: { aspect_ratio?: string; resolution?: string; refresh?: boolean } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.aspect_ratio) query.set("aspect_ratio", params.aspect_ratio);
    if (params.resolution) query.set("resolution", params.resolution);
    if (params.refresh) query.set("refresh", "true");
    const suffix = query.toString();
    return request<FacecamState>(`/api/projects/${projectId}/facecam${suffix ? `?${suffix}` : ""}`);
  },

  updateProjectFacecam: (
    projectId: string,
    payload: FacecamSelectionUpdate,
    params: { aspect_ratio?: string; resolution?: string } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.aspect_ratio) query.set("aspect_ratio", params.aspect_ratio);
    if (params.resolution) query.set("resolution", params.resolution);
    const suffix = query.toString();
    return request<FacecamState>(`/api/projects/${projectId}/facecam${suffix ? `?${suffix}` : ""}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  redetectProjectFacecam: (
    projectId: string,
    params: { aspect_ratio?: string; resolution?: string } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.aspect_ratio) query.set("aspect_ratio", params.aspect_ratio);
    if (params.resolution) query.set("resolution", params.resolution);
    const suffix = query.toString();
    return request<FacecamState>(`/api/projects/${projectId}/facecam/detect${suffix ? `?${suffix}` : ""}`, {
      method: "POST",
    });
  },

  createProject: (payload: { title: string; source_type?: "upload" | "url"; source_url?: string | null; settings?: Partial<AnalysisSettings> }) =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify(payload) }),

  updateProject: (projectId: string, payload: { title?: string; settings?: Partial<AnalysisSettings> }) =>
    request<Project>(`/api/projects/${projectId}`, { method: "PATCH", body: JSON.stringify(payload) }),

  deleteProject: (projectId: string) =>
    request<void>(`/api/projects/${projectId}`, { method: "DELETE" }),

  uploadSource: (projectId: string, file: File, onProgress?: (percent: number) => void, signal?: AbortSignal) =>
    new Promise<Project>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/projects/${projectId}/upload`);
      xhr.responseType = "json";
      xhr.timeout = 0;
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) {
          onProgress(Math.min(100, (event.loaded / event.total) * 100));
        }
      };
      xhr.onload = () => {
        const body = xhr.response ?? xhr.responseText;
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(body as Project);
        } else {
          reject(parseError(xhr.status, body, `Upload failed with HTTP ${xhr.status}.`));
        }
      };
      xhr.onerror = () =>
        reject(new ApiError("The upload was interrupted. Check that the backend is still running."));
      xhr.ontimeout = () => reject(new ApiError("The upload timed out."));
      xhr.onabort = () => reject(new ApiError("Upload cancelled.", { code: "ABORTED" }));
      signal?.addEventListener("abort", () => xhr.abort(), { once: true });
      const form = new FormData();
      form.append("file", file);
      xhr.send(form);
    }),

  ingestUrl: (projectId: string, url: string) =>
    request<Project>(`/api/projects/${projectId}/source-url`, {
      method: "POST",
      body: JSON.stringify({ url }),
    }),

  analyzeProject: (projectId: string) =>
    request<JobCreateResponse>(`/api/projects/${projectId}/analyze`, { method: "POST" }),

  renderApproved: (
    projectId: string,
    payload: { clip_ids?: string[]; render_settings?: RenderSettings; force?: boolean },
  ) =>
    request<JobCreateResponse>(`/api/projects/${projectId}/render-approved`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getTranscript: (projectId: string) => request<Transcript>(`/api/projects/${projectId}/transcript`),

  getProjectClips: (projectId: string, status?: string) => {
    const suffix = status ? `?status=${encodeURIComponent(status)}` : "";
    return request<ClipList>(`/api/projects/${projectId}/clips${suffix}`);
  },

  listJobs: (params: { project_id?: string; status?: string; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.project_id) query.set("project_id", params.project_id);
    if (params.status) query.set("status", params.status);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const suffix = query.toString();
    return request<JobList>(`/api/jobs${suffix ? `?${suffix}` : ""}`);
  },

  getJob: (jobId: string) => request<Job>(`/api/jobs/${jobId}`),

  retryJob: (jobId: string) => request<JobCreateResponse>(`/api/jobs/${jobId}/retry`, { method: "POST" }),

  cancelJob: (jobId: string) => request<Job>(`/api/jobs/${jobId}/cancel`, { method: "POST" }),

  pauseJob: (jobId: string) => request<Job>(`/api/jobs/${jobId}/pause`, { method: "POST" }),

  resumeJob: (jobId: string) => request<Job>(`/api/jobs/${jobId}/resume`, { method: "POST" }),

  getClip: (clipId: string) => request<Clip>(`/api/clips/${clipId}`),

  updateClip: (clipId: string, payload: ClipUpdate) =>
    request<ClipStatusResponse>(`/api/clips/${clipId}`, { method: "PATCH", body: JSON.stringify(payload) }),

  approveClip: (clipId: string) =>
    request<ClipStatusResponse>(`/api/clips/${clipId}/approve`, { method: "POST" }),

  rejectClip: (clipId: string) =>
    request<ClipStatusResponse>(`/api/clips/${clipId}/reject`, { method: "POST" }),

  detectClipMood: (clipId: string, payload: { force?: boolean; mood?: MoodId | null } = {}) =>
    request<ClipStatusResponse>(`/api/clips/${clipId}/mood`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getClipMetadata: (clipId: string) => request<MetadataResponse>(`/api/clips/${clipId}/metadata`),

  updateClipMetadata: (clipId: string, payload: MetadataUpdate) =>
    request<MetadataResponse>(`/api/clips/${clipId}/metadata`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  generateClipMetadata: (clipId: string, payload: { force?: boolean; platform?: MetadataPlatform | null } = {}) =>
    request<MetadataResponse>(`/api/clips/${clipId}/metadata/generate`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  renderClip: (clipId: string, renderSettings?: RenderSettings) =>
    request<JobCreateResponse>(`/api/clips/${clipId}/render`, {
      method: "POST",
      body: JSON.stringify({ render_settings: renderSettings ?? null }),
    }),

  listExports: (projectId?: string) => {
    const suffix = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return request<ExportList>(`/api/exports${suffix}`);
  },

  getExport: (clipId: string) => request<ExportItem>(`/api/exports/${clipId}`),

  regenerateExport: (clipId: string, renderSettings?: RenderSettings) =>
    request<JobCreateResponse>(`/api/exports/${clipId}/regenerate`, {
      method: "POST",
      body: JSON.stringify({ render_settings: renderSettings ?? null }),
    }),

  capabilities: () => request<SystemCapabilities>("/api/system/capabilities"),

  listMusic: () => request<{ items: MusicTrack[] }>("/api/system/music"),

  uploadMusic: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<MusicTrack>("/api/system/music", { method: "POST", body: form });
  },

  deleteMusic: (name: string) =>
    request<void>(`/api/system/music/${encodeURIComponent(name)}`, { method: "DELETE" }),

  /* -- Connected accounts ------------------------------------------------- */

  listAccounts: () => request<AccountsResponse>("/api/accounts"),

  connectAccount: (platform: SocialPlatform, returnPath = "/settings") =>
    request<ConnectResponse>(`/api/accounts/${platform}/connect`, {
      method: "POST",
      body: JSON.stringify({ return_path: returnPath }),
    }),

  disconnectAccount: (platform: SocialPlatform) =>
    request<{ platform: SocialPlatform; message: string }>(`/api/accounts/${platform}/disconnect`, {
      method: "POST",
    }),

  refreshAccount: (platform: SocialPlatform) =>
    request<ConnectResponse>(`/api/accounts/${platform}/refresh`, { method: "POST" }),

  /* -- Publishing --------------------------------------------------------- */

  getPublishDefaults: (clipId: string) => request<PublishDefaults>(`/api/clips/${clipId}/publish`),

  publishClip: (clipId: string, payload: PublishRequest) =>
    request<PublishResponse>(`/api/clips/${clipId}/publish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  uploadPublishThumbnail: (clipId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{ thumbnail_url: string; message: string }>(`/api/clips/${clipId}/publish/thumbnail`, {
      method: "POST",
      body: form,
    });
  },

  deletePublishThumbnail: (clipId: string) =>
    request<{ message: string }>(`/api/clips/${clipId}/publish/thumbnail`, { method: "DELETE" }),

  listPublishJobs: (
    params: {
      clip_id?: string;
      project_id?: string;
      platform?: SocialPlatform;
      status?: string;
      limit?: number;
      offset?: number;
    } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.clip_id) query.set("clip_id", params.clip_id);
    if (params.project_id) query.set("project_id", params.project_id);
    if (params.platform) query.set("platform", params.platform);
    if (params.status) query.set("status", params.status);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const suffix = query.toString();
    return request<PublishList>(`/api/publish/jobs${suffix ? `?${suffix}` : ""}`);
  },

  getPublishJob: (jobId: string) => request<PublishJob>(`/api/publish/jobs/${jobId}`),

  retryPublishJob: (jobId: string) =>
    request<PublishJob>(`/api/publish/jobs/${jobId}/retry`, { method: "POST" }),

  cancelPublishJob: (jobId: string) =>
    request<PublishJob>(`/api/publish/jobs/${jobId}/cancel`, { method: "POST" }),

  /* -- Auto Edit & Upload ------------------------------------------------ */

  getAutoEditSettings: () => request<AutoEditSettings>("/api/settings/auto-edit"),

  updateAutoEditSettings: (payload: AutoEditSettingsUpdate) =>
    request<AutoEditSettings>("/api/settings/auto-edit", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  autoEditClip: (clipId: string) =>
    request<AutoProcessRun>(`/api/clips/${clipId}/auto-edit`, { method: "POST" }),

  /* -- Auto process & publish -------------------------------------------- */

  createAutoProcessRun: (projectId: string, config: AutoProcessConfig) =>
    request<AutoProcessRun>(`/api/projects/${projectId}/auto-process`, {
      method: "POST",
      body: JSON.stringify({ config }),
    }),

  getProjectAutoProcessRun: (projectId: string) =>
    request<AutoProcessRun>(`/api/projects/${projectId}/auto-process`),

  getAutoProcessRun: (runId: string) => request<AutoProcessRun>(`/api/auto-process/runs/${runId}`),

  listAutoProcessRuns: (projectId?: string, limit = 20) => {
    const query = new URLSearchParams();
    if (projectId) query.set("project_id", projectId);
    query.set("limit", String(limit));
    return request<AutoProcessRunList>(`/api/auto-process/runs?${query.toString()}`);
  },

  cancelAutoProcessRun: (runId: string) =>
    request<AutoProcessRun>(`/api/auto-process/runs/${runId}/cancel`, { method: "POST" }),

  approveAllAutoProcessClips: (runId: string) =>
    request<AutoProcessRun>(`/api/auto-process/runs/${runId}/approve-all`, { method: "POST" }),

  retryAutoProcessClip: (rowId: string) =>
    request<AutoProcessRun>(`/api/auto-process/clips/${rowId}/retry`, { method: "POST" }),

  rerenderAutoProcessClip: (rowId: string) =>
    request<AutoProcessRun>(`/api/auto-process/clips/${rowId}/rerender`, { method: "POST" }),

  updateAutoProcessClipMetadata: (
    rowId: string,
    payload: { youtube?: Partial<AutoProcessRun["clips"][number]["youtube_metadata"]>; instagram?: Partial<AutoProcessRun["clips"][number]["instagram_metadata"]> },
  ) =>
    request<AutoProcessRun>(`/api/auto-process/clips/${rowId}/metadata`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  approveAutoProcessClip: (rowId: string) =>
    request<AutoProcessRun>(`/api/auto-process/clips/${rowId}/approve`, { method: "POST" }),

  publishAutoProcessClip: (
    rowId: string,
    payload: { platforms: SocialPlatform[]; confirm_public?: boolean },
  ) =>
    request<AutoProcessRun>(`/api/auto-process/clips/${rowId}/publish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /* -- Live clipping ------------------------------------------------------ */

  getLivePlatforms: () => request<LivePlatforms>("/api/live/platforms"),

  listLiveSessions: (limit = 50) => request<LiveSessionList>(`/api/live/sessions?limit=${limit}`),

  createLiveSession: (payload: LiveSessionCreate) =>
    request<LiveSession>("/api/live/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getLiveSession: (sessionId: string) => request<LiveSession>(`/api/live/sessions/${sessionId}`),

  updateLiveSession: (sessionId: string, payload: LiveSessionUpdate) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  pauseLiveSession: (sessionId: string) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}/pause`, { method: "POST" }),

  resumeLiveSession: (sessionId: string) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}/resume`, { method: "POST" }),

  stopLiveSession: (sessionId: string) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}/stop`, { method: "POST" }),

  disconnectLiveSession: (sessionId: string) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}/disconnect`, { method: "POST" }),

  reconnectLiveSession: (sessionId: string) =>
    request<LiveSession>(`/api/live/sessions/${sessionId}/reconnect`, { method: "POST" }),

  getLiveDashboard: (sessionId: string) =>
    request<LiveDashboard>(`/api/live/sessions/${sessionId}/dashboard`),

  listLiveEvents: (sessionId: string, limit = 100) =>
    request<LiveEvent[]>(`/api/live/sessions/${sessionId}/events?limit=${limit}`),

  listLiveMoments: (sessionId: string, limit = 100) =>
    request<LiveMoment[]>(`/api/live/sessions/${sessionId}/moments?limit=${limit}`),

  createManualLiveClip: (sessionId: string, payload: ManualLiveClipRequest) =>
    request<LiveClip>(`/api/live/sessions/${sessionId}/manual-clip`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  clipLiveMoment: (sessionId: string, momentId: string, payload: ClipLiveMomentRequest = {}) =>
    request<LiveClip>(`/api/live/sessions/${sessionId}/moments/${momentId}/clip`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listLiveClips: (
    params: {
      platform?: string;
      session_id?: string;
      search?: string;
      min_score?: number;
      sort?: "recent" | "score" | "oldest";
      limit?: number;
      offset?: number;
    } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.platform && params.platform !== "all") query.set("platform", params.platform);
    if (params.session_id) query.set("session_id", params.session_id);
    if (params.search) query.set("search", params.search);
    if (params.min_score != null) query.set("min_score", String(params.min_score));
    if (params.sort) query.set("sort", params.sort);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const suffix = query.toString();
    return request<LiveClipList>(`/api/live/clips${suffix ? `?${suffix}` : ""}`);
  },

  getLiveClip: (liveClipId: string) => request<LiveClip>(`/api/live/clips/${liveClipId}`),

  renameLiveClip: (liveClipId: string, title: string) =>
    request<LiveClip>(`/api/live/clips/${liveClipId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),

  deleteLiveClip: (liveClipId: string) =>
    request<void>(`/api/live/clips/${liveClipId}`, { method: "DELETE" }),

  retryLiveClip: (liveClipId: string) =>
    request<LiveClip>(`/api/live/clips/${liveClipId}/retry`, { method: "POST" }),
};
