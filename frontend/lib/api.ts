import type {
  Asset,
  ChatTurn,
  Health,
  Job,
  Project,
  UploadSession,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail: unknown = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail ?? body;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(
      typeof detail === "string" ? detail : JSON.stringify(detail),
    );
  }
  return (await res.json()) as T;
}

export interface ChatBody {
  message: string;
  upload_id?: string | null;
  upload_ids?: string[] | null;
  job_id?: string | null;
  settings?: unknown;
}

export const api = {
  health: () => request<Health>("/api/health"),

  capabilities: () =>
    request<{ looks: string[]; transitions: string[]; music_tracks: string[] }>(
      "/api/capabilities",
    ),

  createProject: (title?: string) =>
    request<Project>("/api/projects", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),

  getProject: (id: string) => request<Project>(`/api/projects/${id}`),

  listAssets: (projectId: string) =>
    request<Asset[]>(`/api/projects/${projectId}/uploads`),

  chat: (projectId: string, body: ChatBody) =>
    request<ChatTurn>(`/api/projects/${projectId}/chat`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getJob: (id: string) => request<Job>(`/api/jobs/${id}`),

  retryJob: (id: string) =>
    request<Job>(`/api/jobs/${id}/retry`, { method: "POST" }),

  initUpload: (body: {
    filename: string;
    size_bytes: number;
    content_type?: string;
    project_id?: string;
  }) =>
    request<UploadSession>("/api/uploads", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getUpload: (id: string) => request<UploadSession>(`/api/uploads/${id}`),

  putChunk: async (uploadId: string, index: number, blob: Blob, signal?: AbortSignal) => {
    const res = await fetch(`/api/uploads/${uploadId}/chunks/${index}`, {
      method: "PUT",
      body: blob,
      headers: { "Content-Type": "application/octet-stream" },
      signal,
    });
    if (!res.ok) throw new Error(`Chunk ${index} failed (${res.status})`);
    return (await res.json()) as { received: number; total: number };
  },

  completeUpload: (id: string) =>
    request<{ upload: UploadSession; duration_s: number | null; width: number | null; height: number | null }>(
      `/api/uploads/${id}/complete`,
      { method: "POST" },
    ),
};
