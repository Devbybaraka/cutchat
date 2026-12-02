"use client";

import { useState } from "react";
import type { EditPlan, Job } from "@/lib/types";

const TERMINAL = ["done", "failed", "canceled"];

const LOOK_LABEL: Record<string, string> = {
  cinematic: "Cinematic look",
  warm: "Warm look",
  cool: "Cool look",
  vivid: "Vivid look",
  mono: "Black & white",
  vintage: "Vintage look",
};

function fmtDuration(seconds: number | null | undefined): string {
  if (!seconds || Number.isNaN(seconds)) return "—";
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function presetLabel(preset: string): string {
  switch (preset) {
    case "kinetic_yellow":
      return "Kinetic yellow captions";
    case "kinetic_white":
      return "Bold white captions";
    case "karaoke_pill":
      return "Karaoke captions";
    default:
      return "Minimal captions";
  }
}

function ratio(aspect: string | undefined): string {
  switch (aspect) {
    case "1:1":
      return "1 / 1";
    case "16:9":
      return "16 / 9";
    default:
      return "9 / 16";
  }
}

export default function VideoCard({
  job,
  onRevise,
  onRetry,
}: {
  job: Job;
  onRevise: (job: Job, prompt: string) => Promise<void>;
  onRetry: (job: Job) => Promise<void>;
}) {
  const [revision, setRevision] = useState("");
  const [sending, setSending] = useState(false);

  const plan: EditPlan | null = job.plan;
  const isDone = job.status === "done" && !!job.video_url;
  const isFailed = job.status === "failed";
  const isPending = !TERMINAL.includes(job.status);
  const percent = Math.round((job.progress ?? 0) * 100);
  const stats = job.stats;

  async function submitRevision() {
    const text = revision.trim();
    if (!text || sending) return;
    setSending(true);
    try {
      await onRevise(job, text);
      setRevision("");
    } finally {
      setSending(false);
    }
  }

  return (
    <article className="card">
      <header className="card-head">
        <span className="tag">v{job.version}</span>
        <p className="card-prompt">&ldquo;{job.prompt}&rdquo;</p>
        <span className="card-status">
          {isDone ? "Ready" : isFailed ? "Failed" : job.stage || job.status}
        </span>
      </header>

      {isDone ? (
        <div className="preview" style={{ aspectRatio: ratio(plan?.aspect) }}>
          <video
            key={job.id}
            src={job.video_url ?? undefined}
            poster={job.thumb_url ?? undefined}
            controls
            playsInline
            preload="metadata"
          />
        </div>
      ) : (
        <div className="placeholder" style={{ aspectRatio: ratio(plan?.aspect) }}>
          {isFailed ? (
            <>
              <strong>Render failed</strong>
              <p style={{ margin: 0, maxWidth: 300 }}>{job.error?.split("\n")[0]}</p>
            </>
          ) : (
            <>
              <div className="scan" />
              <p style={{ margin: 0 }}>{job.stage || "Queued"}…</p>
              <small style={{ opacity: 0.65 }}>{percent}%</small>
            </>
          )}
        </div>
      )}

      {isPending && (
        <div className="progress">
          <span style={{ width: `${Math.max(percent, 4)}%` }} />
        </div>
      )}

      <div className="card-body">
        {plan && (
          <div className="chips">
            <span className="chip">{plan.aspect}</span>
            {stats?.clips ? (
              <span className="chip">
                {stats.clips} clip{stats.clips === 1 ? "" : "s"}
              </span>
            ) : null}
            <span className="chip">
              {plan.captions.enabled ? presetLabel(plan.captions.preset) : "No captions"}
            </span>
            {plan.look && plan.look !== "none" && (
              <span className="chip">{LOOK_LABEL[plan.look] ?? `${plan.look} look`}</span>
            )}
            {stats?.transitions?.length ? (
              <span className="chip">{stats.transitions.join(" + ")} transitions</span>
            ) : null}
            {stats?.cuts_on_beat && stats?.bpm ? (
              <span className="chip">
                {Math.round(stats.bpm)} BPM · {stats.cuts_on_beat} cut
                {stats.cuts_on_beat === 1 ? "" : "s"} on beat
              </span>
            ) : null}
            {plan.remove_fillers && <span className="chip">Filler words cut</span>}
            {plan.remove_silence && <span className="chip">Dead air cut</span>}
            {stats?.voiceover && <span className="chip">Voiceover</span>}
            {stats?.audio_only && <span className="chip">Waveform visual</span>}
            {plan.hook_title && <span className="chip">Hook: {plan.hook_title}</span>}
            {plan.music.enabled && plan.music.track && (
              <span className="chip">{plan.music.track} bed</span>
            )}
            {plan.punch_zoom && <span className="chip">Punch-in</span>}
          </div>
        )}

        {stats && (
          <div className="stats">
            <div className="stat">
              <b>{fmtDuration(stats.output_duration_s)}</b>
              <span>final length</span>
            </div>
            <div className="stat">
              <b>−{fmtDuration(stats.removed_s)}</b>
              <span>trimmed</span>
            </div>
            <div className="stat">
              <b>{stats.silence_cuts + stats.filler_cuts}</b>
              <span>cuts</span>
            </div>
            <div className="stat">
              <b>{stats.captions}</b>
              <span>caption cues</span>
            </div>
            <div className="stat">
              <b>
                {stats.width}×{stats.height}
              </b>
              <span>output</span>
            </div>
          </div>
        )}

        {isFailed && job.error && <div className="card-error">{job.error}</div>}

        <div className="actions">
          {isDone && (
            <>
              <a className="btn primary" href={job.video_url ?? "#"} download={`cutchat-v${job.version}.mp4`}>
                Download MP4
              </a>
              <a className="btn" href={job.video_url ?? "#"} target="_blank" rel="noreferrer">
                Open in new tab
              </a>
            </>
          )}
          {isFailed && (
            <button className="btn" onClick={() => onRetry(job)}>
              Retry render
            </button>
          )}
        </div>

        {isDone && (
          <div className="revise">
            <textarea
              value={revision}
              onChange={(e) => setRevision(e.target.value)}
              placeholder="Ask for another pass — “make it black and white”, “fade between clips”…"
              rows={1}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void submitRevision();
                }
              }}
            />
            <button className="btn" disabled={sending || !revision.trim()} onClick={submitRevision}>
              {sending ? "Sending…" : "Revise"}
            </button>
          </div>
        )}
      </div>
    </article>
  );
}
