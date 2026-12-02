"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { uploadResumable, type UploadProgress } from "@/lib/upload";
import type {
  Asset,
  ClipConfig,
  EditPlan,
  Health,
  Job,
  Message,
  Project,
  RenderSettings,
} from "@/lib/types";
import Timeline from "./Timeline";
import VideoCard from "./VideoCard";

const PROJECT_KEY = "cutchat.projectId";
const TERMINAL = ["done", "failed", "canceled"];
const AUDIO_RE = /\.(mp3|wav|m4a|aac|ogg|oga|flac|opus)$/i;

const EXAMPLES = [
  "Cut the boring parts and add dynamic yellow captions",
  "Make it a 9:16 short with a cinematic look and fades",
  "Add a hook title that says \"Wait for it\"",
  "Turn this voice memo into a waveform video",
];

const DEFAULT_SETTINGS: RenderSettings = {
  aspect: "9:16",
  look: "none",
  transition: "cut",
  beatSync: true,
  speed: 1,
  captionsEnabled: true,
  captionsPreset: "kinetic_yellow",
  musicEnabled: false,
  musicTrack: "",
  punchZoom: false,
  hookTitle: "",
};

function clock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function humanSize(bytes: number): string {
  if (bytes > 1024 * 1024 * 1024) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes > 1024 * 1024) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function isAudioFile(file: File): boolean {
  return file.type.startsWith("audio") || AUDIO_RE.test(file.name);
}

function readDuration(file: File, kind: "video" | "audio"): Promise<number | null> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const el = document.createElement(kind === "audio" ? "audio" : "video");
    el.preload = "metadata";
    el.onloadedmetadata = () => {
      const d = Number.isFinite(el.duration) ? el.duration : null;
      URL.revokeObjectURL(url);
      resolve(d);
    };
    el.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(null);
    };
    el.src = url;
  });
}

function assetToClip(asset: Asset): ClipConfig {
  return {
    uploadId: asset.id,
    filename: asset.filename,
    kind: asset.kind,
    duration: asset.duration_s,
    trimStart: 0,
    trimEnd: asset.duration_s,
    speed: 1,
    look: "",
    transition: "",
    mute: false,
  };
}

function planToSettings(plan: EditPlan, current: RenderSettings): RenderSettings {
  return {
    ...current,
    aspect:
      plan.aspect === "1:1" || plan.aspect === "16:9" || plan.aspect === "9:16"
        ? plan.aspect
        : current.aspect,
    look: plan.look ?? "none",
    transition: plan.transition ?? "cut",
    beatSync: plan.beat_sync ?? current.beatSync,
    speed: plan.speed ?? 1,
    captionsEnabled: plan.captions?.enabled ?? current.captionsEnabled,
    captionsPreset: plan.captions?.preset ?? current.captionsPreset,
    musicEnabled: plan.music?.enabled ?? current.musicEnabled,
    musicTrack: plan.music?.track ?? current.musicTrack,
    punchZoom: plan.punch_zoom ?? current.punchZoom,
    hookTitle: plan.hook_title ?? "",
  };
}

export default function ChatStudio() {
  const [project, setProject] = useState<Project | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [draft, setDraft] = useState("");
  const [clips, setClips] = useState<ClipConfig[]>([]);
  const [settings, setSettings] = useState<RenderSettings>(DEFAULT_SETTINGS);
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [uploadingName, setUploadingName] = useState<string | null>(null);
  const [booting, setBooting] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fileRef = useRef<HTMLInputElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const jobsRef = useRef<Job[]>([]);
  const clipsRef = useRef<ClipConfig[]>([]);
  const sendingRef = useRef(false);
  const syncedRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    jobsRef.current = jobs;
  }, [jobs]);

  useEffect(() => {
    clipsRef.current = clips;
  }, [clips]);

  useEffect(() => {
    sendingRef.current = sending;
  }, [sending]);

  // ---------------------------------------------------------------- bootstrap
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [report, saved] = await Promise.all([
          api.health().catch(() => null),
          Promise.resolve(typeof window !== "undefined" ? localStorage.getItem(PROJECT_KEY) : null),
        ]);
        if (cancelled) return;
        setHealth(report);

        let loaded: Project | null = null;
        if (saved) loaded = await api.getProject(saved).catch(() => null);
        if (!loaded) loaded = await api.createProject("My timeline");
        if (cancelled) return;

        localStorage.setItem(PROJECT_KEY, loaded.id);
        setProject(loaded);
        setMessages(loaded.messages);
        setJobs([...loaded.jobs].reverse());

        const assets = await api.listAssets(loaded.id).catch(() => [] as Asset[]);
        if (cancelled) return;
        setClips(assets.map(assetToClip));

        const latest = [...loaded.jobs].pop();
        if (latest?.plan) setSettings((prev) => planToSettings(latest.plan as EditPlan, prev));
      } catch (err) {
        if (cancelled) return;
        setError(
          err instanceof Error
            ? `${err.message} — is the FastAPI server running on 127.0.0.1:8000?`
            : "Could not reach the API.",
        );
      } finally {
        if (!cancelled) setBooting(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // ------------------------------------------------------------------ polling
  useEffect(() => {
    const timer = setInterval(async () => {
      const active = jobsRef.current.filter((j) => !TERMINAL.includes(j.status));
      if (active.length === 0) return;
      const fresh = await Promise.all(active.map((j) => api.getJob(j.id).catch(() => null)));
      setJobs((prev) => prev.map((job) => fresh.find((f) => f && f.id === job.id) ?? job));

      // Mirror the finished render back into the toolbar so the next revision
      // builds on what was actually rendered instead of resetting defaults.
      const finished = fresh
        .filter((job): job is Job => !!job && job.status === "done" && !!job.plan)
        .sort((a, b) => b.version - a.version);
      const newest = finished[0];
      if (newest && !syncedRef.current.has(newest.id)) {
        syncedRef.current.add(newest.id);
        setSettings((prev) => planToSettings(newest.plan as EditPlan, prev));
      }
    }, 1500);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, sending]);

  // -------------------------------------------------------------------- media
  async function handleFiles(files: FileList | null) {
    if (!files || files.length === 0) return;
    if (!project) {
      setError("The project is still loading — try again in a second.");
      return;
    }
    const list = Array.from(files).slice(0, 12);
    for (const file of list) {
      setUploadingName(file.name);
      setProgress({ percent: 0, uploadedBytes: 0, totalBytes: file.size, attempt: 1 });
      try {
        const session = await uploadResumable(file, {
          projectId: project.id,
          onProgress: setProgress,
        });
        const kind: ClipConfig["kind"] = isAudioFile(file) ? "audio" : "video";
        const duration = (await readDuration(file, kind)) ?? 0;
        setClips((prev) => [
          ...prev,
          {
            uploadId: session.id,
            filename: session.filename,
            kind,
            duration,
            trimStart: 0,
            trimEnd: duration,
            speed: 1,
            look: "",
            transition: "",
            mute: false,
          },
        ]);
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : `${file.name} failed to upload`);
      }
    }
    setUploadingName(null);
    setProgress(null);
    if (fileRef.current) fileRef.current.value = "";
  }

  function moveClip(uploadId: string, direction: -1 | 1) {
    setClips((prev) => {
      const index = prev.findIndex((clip) => clip.uploadId === uploadId);
      const target = index + direction;
      if (index < 0 || target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  function patchClip(uploadId: string, patch: Partial<ClipConfig>) {
    setClips((prev) =>
      prev.map((clip) => {
        if (clip.uploadId !== uploadId) return clip;
        const next = { ...clip, ...patch };
        next.trimStart = Math.max(0, next.trimStart);
        if (next.duration > 0) {
          next.trimEnd = Math.min(next.trimEnd || next.duration, next.duration);
          if (next.trimEnd <= next.trimStart + 0.2) {
            next.trimEnd = Math.min(next.duration, next.trimStart + 0.3);
          }
        }
        return next;
      }),
    );
  }

  function patchSettings(patch: Partial<RenderSettings>) {
    setSettings((prev) => ({ ...prev, ...patch }));
  }

  // ---------------------------------------------------------------------- chat
  function settingsPayload() {
    return {
      aspect: settings.aspect,
      look: settings.look,
      transition: settings.transition,
      beat_sync: settings.beatSync,
      speed: settings.speed,
      punch_zoom: settings.punchZoom,
      captions_enabled: settings.captionsEnabled,
      captions_preset: settings.captionsPreset,
      music_enabled: settings.musicEnabled,
      music_track: settings.musicTrack || null,
      hook_title: settings.hookTitle.trim() || null,
      clips: clips.map((clip) => ({
        upload_id: clip.uploadId,
        trim_start_s: Math.max(0, clip.trimStart || 0),
        trim_end_s:
          clip.duration > 0 && clip.trimEnd > 0 && clip.trimEnd < clip.duration - 0.05
            ? clip.trimEnd
            : null,
        speed: clip.speed,
        look: clip.look || null,
        transition_in: clip.transition || null,
        mute: clip.mute,
      })),
    };
  }

  async function send(text: string, opts: { jobId?: string | null; uploadIds?: string[] } = {}) {
    const body = text.trim();
    if (!body || !project || sendingRef.current) return;

    const uploadIds = opts.uploadIds ?? clipsRef.current.map((clip) => clip.uploadId);
    const jobId = opts.jobId ?? jobsRef.current[0]?.id ?? null;

    const optimisticId = `local-${Date.now()}`;
    const optimistic: Message = {
      id: optimisticId,
      role: "user",
      content: body,
      job_id: null,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimistic]);
    setDraft("");
    setSending(true);
    setError(null);

    try {
      const turn = await api.chat(project.id, {
        message: body,
        upload_ids: uploadIds.length ? uploadIds : null,
        job_id: jobId,
        settings: settingsPayload(),
      });
      setMessages((prev) => {
        const next = prev.filter((m) => m.id !== optimisticId);
        next.push(turn.message);
        if (turn.assistant) next.push(turn.assistant);
        return next;
      });
      if (turn.job) {
        const created = turn.job;
        setJobs((prev) => [created, ...prev.filter((j) => j.id !== created.id)]);
      }
    } catch (err) {
      setMessages((prev) => prev.filter((m) => m.id !== optimisticId));
      setDraft(body);
      setError(err instanceof Error ? err.message : "The request failed");
    } finally {
      setSending(false);
    }
  }

  async function renderTimeline() {
    if (clipsRef.current.length === 0) {
      setError("Add a video clip or an audio file to the timeline first.");
      return;
    }
    await send(`Render the timeline with ${clipsRef.current.length} source${clipsRef.current.length === 1 ? "" : "s"}.`, {
      uploadIds: clipsRef.current.map((clip) => clip.uploadId),
    });
  }

  async function handleRevise(job: Job, prompt: string) {
    await send(prompt, { jobId: job.id });
  }

  async function handleRetry(job: Job) {
    try {
      const updated = await api.retryJob(job.id);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Retry failed");
    }
  }

  async function newProject() {
    try {
      const created = await api.createProject("New timeline");
      localStorage.setItem(PROJECT_KEY, created.id);
      setProject(created);
      setMessages([]);
      setJobs([]);
      setClips([]);
      setSettings(DEFAULT_SETTINGS);
      setError(null);
      setDraft("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create a project");
    }
  }

  const busy = sending || !!uploadingName || booting;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">▶</div>
          <div className="brand-text">
            <strong>CutChat</strong>
            <span>chat-to-video editor</span>
          </div>
        </div>

        <div className="topbar-right">
          <span className="chip">
            <i className={`dot ${health?.ffmpeg ? "" : health ? "bad" : "idle"}`} />
            FFmpeg {health ? (health.ffmpeg ? "ready" : "missing") : "…"}
          </span>
          <span className="chip">
            <i className={`dot ${health?.faster_whisper ? "" : health ? "bad" : "idle"}`} />
            Whisper {health ? (health.faster_whisper ? "ready" : "off") : "…"}
          </span>
          <span className="chip">
            <i className={`dot ${health?.llm_planner ? "" : "idle"}`} />
            Planner {health?.llm_planner ? "LLM" : "rules"}
          </span>
          <button className="ghost-btn" onClick={newProject} disabled={booting}>
            New project
          </button>
        </div>
      </header>

      <div className="main">
        {/* ------------------------------------------------------------- chat */}
        <section className="chat">
          {health && !health.ffmpeg && (
            <div className="banner">
              FFmpeg was not found on the API host. Install it and restart the backend, or renders will
              fail at the compose step.
            </div>
          )}
          {error && <div className="banner error">{error}</div>}

          <div className="messages" ref={scrollRef}>
            {messages.length === 0 && !booting && (
              <div className="empty-chat">
                <strong>Describe the edit, not the timeline.</strong>
                Drop clips, a voice memo or a podcast track on the timeline below, then say what you
                want. I transcribe every source, cut dead air, arrange the clips, grade them and burn
                word-synced captions.
              </div>
            )}

            {messages.map((message) => (
              <div key={message.id} className={`msg ${message.role}`}>
                <span className="who">{message.role === "user" ? "You" : "CutChat"}</span>
                <div className="bubble">{message.content}</div>
                <span className="msg-time">{clock(message.created_at)}</span>
              </div>
            ))}

            {sending && (
              <div className="msg assistant">
                <span className="who">CutChat</span>
                <div className="bubble" style={{ opacity: 0.7 }}>
                  Working on it…
                </div>
              </div>
            )}
          </div>

          <div className="composer-wrap">
            {uploadingName && progress && (
              <div className="attachment">
                <span className="name">{uploadingName}</span>
                <span className="meta">
                  {progress.percent}% · {humanSize(progress.uploadedBytes)} / {humanSize(progress.totalBytes)}
                  {progress.attempt > 1 ? ` · retry ${progress.attempt}` : ""}
                </span>
                <div className="mini-progress" style={{ width: "100%" }}>
                  <span style={{ width: `${progress.percent}%` }} />
                </div>
              </div>
            )}

            {clips.length > 0 && (
              <div className="attachment">
                <span className="name">
                  {clips.length} source{clips.length === 1 ? "" : "s"} on the timeline
                </span>
                <span className="meta">edit below, or just describe it</span>
              </div>
            )}

            <div className="composer">
              <button
                className="icon-btn"
                title="Add video or audio"
                onClick={() => fileRef.current?.click()}
                disabled={booting || !!uploadingName}
              >
                +
              </button>
              <textarea
                value={draft}
                rows={1}
                placeholder={
                  jobs.length > 0
                    ? "Ask for a revision — “make it black and white”, “fade between clips”…"
                    : "Cut the boring parts and add yellow captions"
                }
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void send(draft);
                  }
                }}
              />
              <button
                className="send-btn"
                onClick={() => void send(draft)}
                disabled={!draft.trim() || busy || !project}
              >
                {sending ? "…" : "Send"}
              </button>
            </div>

            <p className="hint">
              Enter to send · Shift+Enter for a new line · uploads go in 4 MB chunks and resume after a
              dropped connection.
            </p>

            <input
              ref={fileRef}
              type="file"
              accept="video/*,audio/*,.mp4,.mov,.m4v,.webm,.mkv,.mp3,.wav,.m4a,.aac,.ogg,.flac,.opus"
              multiple
              hidden
              onChange={(e) => void handleFiles(e.target.files)}
            />
          </div>
        </section>

        {/* ------------------------------------------------------------ stage */}
        <section className="stage">
          <div className="stage-head">
            <h2>Output</h2>
            <span>
              {jobs.length === 0
                ? "nothing rendered yet"
                : `${jobs.length} version${jobs.length === 1 ? "" : "s"} · newest first`}
            </span>
          </div>

          {jobs.length === 0 ? (
            <div className="stage-empty">
              <h3>Your edit lands here</h3>
              <p style={{ margin: 0 }}>
                Finished renders show up as cards you can preview, download and revise with one more
                sentence.
              </p>
              <div className="examples">
                {EXAMPLES.map((example) => (
                  <button key={example} className="example" onClick={() => setDraft(example)}>
                    {example}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            jobs.map((job) => (
              <VideoCard key={job.id} job={job} onRevise={handleRevise} onRetry={handleRetry} />
            ))
          )}
        </section>
      </div>

      <Timeline
        clips={clips}
        settings={settings}
        health={health}
        busy={busy}
        rendering={sending}
        uploading={uploadingName}
        progressPercent={progress?.percent ?? null}
        onAdd={(files) => void handleFiles(files)}
        onRemove={(id) => setClips((prev) => prev.filter((clip) => clip.uploadId !== id))}
        onMove={moveClip}
        onClip={patchClip}
        onSettings={patchSettings}
        onRender={() => void renderTimeline()}
      />
    </div>
  );
}
