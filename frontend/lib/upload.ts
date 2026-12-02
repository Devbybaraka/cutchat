import { api } from "./api";
import type { UploadSession } from "./types";

const RESUME_KEY = "cutchat.pendingUpload";

interface ResumeRecord {
  uploadId: string;
  filename: string;
  size: number;
  lastModified: number;
}

export interface UploadProgress {
  percent: number;
  uploadedBytes: number;
  totalBytes: number;
  attempt: number;
}

function fingerprint(file: File) {
  return { filename: file.name, size: file.size, lastModified: file.lastModified };
}

async function withRetry<T>(
  run: (attempt: number) => Promise<T>,
  onAttempt: (attempt: number) => void,
  maxAttempts = 5,
): Promise<T> {
  let lastError: unknown;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    onAttempt(attempt);
    try {
      return await run(attempt);
    } catch (err) {
      lastError = err;
      if (attempt === maxAttempts) break;
      // Exponential backoff: a dropped connection resumes where it left off.
      await new Promise((r) => setTimeout(r, Math.min(8000, 500 * 2 ** (attempt - 1))));
    }
  }
  throw lastError instanceof Error ? lastError : new Error("Upload failed");
}

/**
 * Chunked, resumable upload.
 *
 * 1. Ask the server for a session (it picks a chunk size).
 * 2. PUT each part; retries are idempotent and skip parts already stored.
 * 3. Ask the server to assemble + probe the file.
 *
 * A half-finished upload is remembered in localStorage, so reloading the tab
 * and picking the same file continues instead of restarting.
 */
export async function uploadResumable(
  file: File,
  opts: {
    projectId?: string;
    onProgress?: (p: UploadProgress) => void;
    signal?: AbortSignal;
  } = {},
): Promise<UploadSession> {
  const fp = fingerprint(file);

  let session: UploadSession | null = null;
  try {
    const saved = localStorage.getItem(RESUME_KEY);
    if (saved) {
      const record = JSON.parse(saved) as ResumeRecord;
      if (
        record.filename === fp.filename &&
        record.size === fp.size &&
        record.lastModified === fp.lastModified &&
        record.uploadId
      ) {
        const existing = await api.getUpload(record.uploadId).catch(() => null);
        if (existing && existing.status === "uploading") session = existing;
      }
    }
  } catch {
    /* corrupt resume record — start fresh */
  }

  if (!session) {
    session = await api.initUpload({
      filename: fp.filename,
      size_bytes: fp.size,
      content_type: file.type || "video/mp4",
      project_id: opts.projectId,
    });
  }

  localStorage.setItem(
    RESUME_KEY,
    JSON.stringify({ uploadId: session.id, ...fp } satisfies ResumeRecord),
  );

  const chunkSize = session.chunk_size;
  const total = session.total_chunks;
  const done = new Set<number>(session.received_chunks);
  let uploadedBytes = done.size * chunkSize;

  const report = (attempt: number) =>
    opts.onProgress?.({
      percent: Math.min(99, Math.round((uploadedBytes / Math.max(fp.size, 1)) * 100)),
      uploadedBytes: Math.min(uploadedBytes, fp.size),
      totalBytes: fp.size,
      attempt,
    });

  report(1);

  for (let index = 0; index < total; index += 1) {
    if (opts.signal?.aborted) throw new Error("Upload cancelled");
    if (done.has(index)) continue;

    const start = index * chunkSize;
    const blob = file.slice(start, Math.min(start + chunkSize, fp.size));
    await withRetry(
      (attempt) => api.putChunk(session!.id, index, blob, opts.signal),
      report,
    );
    done.add(index);
    uploadedBytes = Math.min(fp.size, uploadedBytes + blob.size);
    report(1);
  }

  const result = await api.completeUpload(session.id);
  localStorage.removeItem(RESUME_KEY);
  return result.upload;
}
