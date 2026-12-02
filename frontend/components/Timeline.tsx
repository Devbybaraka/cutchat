"use client";

import { useRef } from "react";
import type { ClipConfig, Health, RenderSettings } from "@/lib/types";

const LOOK_LABEL: Record<string, string> = {
  none: "Original",
  cinematic: "Cinematic",
  warm: "Warm",
  cool: "Cool",
  vivid: "Vivid",
  mono: "Black & white",
  vintage: "Vintage",
};

const TRANSITION_LABEL: Record<string, string> = {
  cut: "Hard cut",
  fade: "Fade",
  dissolve: "Dissolve",
  slide: "Slide",
  wipe: "Wipe",
  circle: "Circle",
  dip: "Dip to black",
};

const CAPTION_LABEL: Record<string, string> = {
  kinetic_yellow: "Kinetic yellow",
  kinetic_white: "Bold white",
  karaoke_pill: "Karaoke",
  minimal: "Minimal",
};

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];

function fmt(seconds: number): string {
  if (!seconds || !Number.isFinite(seconds)) return "—";
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

interface Props {
  clips: ClipConfig[];
  settings: RenderSettings;
  health: Health | null;
  busy: boolean;
  rendering: boolean;
  uploading: string | null;
  progressPercent: number | null;
  onAdd: (files: FileList | null) => void;
  onRemove: (uploadId: string) => void;
  onMove: (uploadId: string, direction: -1 | 1) => void;
  onClip: (uploadId: string, patch: Partial<ClipConfig>) => void;
  onSettings: (patch: Partial<RenderSettings>) => void;
  onRender: () => void;
}

export default function Timeline({
  clips,
  settings,
  health,
  busy,
  rendering,
  uploading,
  progressPercent,
  onAdd,
  onRemove,
  onMove,
  onClip,
  onSettings,
  onRender,
}: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const looks = health?.looks?.length ? health.looks : Object.keys(LOOK_LABEL);
  const transitions = health?.transitions?.length
    ? health.transitions
    : Object.keys(TRANSITION_LABEL);
  const tracks = health?.music_tracks ?? [];

  return (
    <section className="timeline">
      <div className="tl-head">
        <h2>Timeline</h2>
        <span className="tl-count">
          {clips.length === 0
            ? "video clips and audio files go here"
            : `${clips.length} source${clips.length === 1 ? "" : "s"}`}
        </span>

        {uploading && (
          <span className="tl-upload">
            {uploading} · {progressPercent ?? 0}%
          </span>
        )}

        <div className="tl-head-actions">
          <button className="btn" onClick={() => inputRef.current?.click()} disabled={busy}>
            + Add media
          </button>
          <button
            className="btn primary"
            onClick={onRender}
            disabled={busy || clips.length === 0}
          >
            {rendering ? "Rendering…" : "Render edit"}
          </button>
        </div>
      </div>

      <div className="tl-tools">
        <label className="tool">
          <span>Format</span>
          <select
            value={settings.aspect}
            onChange={(e) =>
              onSettings({ aspect: e.target.value as RenderSettings["aspect"] })
            }
          >
            <option value="9:16">9:16</option>
            <option value="1:1">1:1</option>
            <option value="16:9">16:9</option>
          </select>
        </label>

        <label className="tool">
          <span>Look</span>
          <select value={settings.look} onChange={(e) => onSettings({ look: e.target.value })}>
            {looks.map((look) => (
              <option key={look} value={look}>
                {LOOK_LABEL[look] ?? look}
              </option>
            ))}
          </select>
        </label>

        <label className="tool">
          <span>Transitions</span>
          <select
            value={settings.transition}
            onChange={(e) => onSettings({ transition: e.target.value })}
          >
            {transitions.map((t) => (
              <option key={t} value={t}>
                {TRANSITION_LABEL[t] ?? t}
              </option>
            ))}
          </select>
        </label>

        <label className="tool">
          <span>Captions</span>
          <select
            value={settings.captionsEnabled ? settings.captionsPreset : "off"}
            onChange={(e) => {
              const value = e.target.value;
              if (value === "off") onSettings({ captionsEnabled: false });
              else onSettings({ captionsEnabled: true, captionsPreset: value });
            }}
          >
            <option value="off">Off</option>
            {Object.keys(CAPTION_LABEL).map((preset) => (
              <option key={preset} value={preset}>
                {CAPTION_LABEL[preset]}
              </option>
            ))}
          </select>
        </label>

        <label className="tool">
          <span>Music</span>
          <select
            value={settings.musicEnabled ? settings.musicTrack || "auto" : "off"}
            onChange={(e) => {
              const value = e.target.value;
              if (value === "off") onSettings({ musicEnabled: false });
              else onSettings({ musicEnabled: true, musicTrack: value === "auto" ? "" : value });
            }}
          >
            <option value="off">No music</option>
            {tracks.length === 0 && <option value="auto">Add tracks first</option>}
            {tracks.map((track) => (
              <option key={track} value={track}>
                {track}
              </option>
            ))}
          </select>
        </label>

        <label className="tool">
          <span>Speed</span>
          <select
            value={settings.speed}
            onChange={(e) => onSettings({ speed: Number(e.target.value) })}
          >
            {SPEEDS.map((speed) => (
              <option key={speed} value={speed}>
                {speed}×
              </option>
            ))}
          </select>
        </label>

        <label className="tool toggle">
          <input
            type="checkbox"
            checked={settings.punchZoom}
            onChange={(e) => onSettings({ punchZoom: e.target.checked })}
          />
          <span>Punch-in</span>
        </label>

        <label className="tool toggle" title="Pull every cut onto the music's beat grid">
          <input
            type="checkbox"
            checked={settings.beatSync}
            onChange={(e) => onSettings({ beatSync: e.target.checked })}
          />
          <span>Beat sync</span>
        </label>

        <input
          className="tool-text"
          value={settings.hookTitle}
          placeholder='Hook title, e.g. "Wait for it…"'
          onChange={(e) => onSettings({ hookTitle: e.target.value })}
        />
      </div>

      <div className="tl-strip">
        {clips.length === 0 ? (
          <button className="tl-empty" onClick={() => inputRef.current?.click()} disabled={busy}>
            <strong>Start your timeline</strong>
            <span>Drop in multiple clips, a voice memo, a podcast MP3 — then edit with a sentence.</span>
          </button>
        ) : (
          clips.map((clip, index) => (
            <article key={clip.uploadId} className={`clip ${clip.kind}`}>
              <header className="clip-top">
                <span className="clip-index">{index + 1}</span>
                <span className="clip-name" title={clip.filename}>
                  {clip.filename}
                </span>
                <span className={`clip-kind ${clip.kind}`}>
                  {clip.kind === "audio" ? "AUDIO" : "VIDEO"}
                </span>
              </header>

              <div className="clip-fields">
                <label>
                  In
                  <input
                    type="number"
                    min={0}
                    step={0.1}
                    value={Number(clip.trimStart.toFixed(2))}
                    onChange={(e) => onClip(clip.uploadId, { trimStart: Number(e.target.value) })}
                  />
                </label>
                <label>
                  Out
                  <input
                    type="number"
                    min={0}
                    step={0.1}
                    value={Number(clip.trimEnd.toFixed(2))}
                    onChange={(e) => onClip(clip.uploadId, { trimEnd: Number(e.target.value) })}
                  />
                </label>
                <label>
                  Speed
                  <select
                    value={clip.speed}
                    onChange={(e) => onClip(clip.uploadId, { speed: Number(e.target.value) })}
                  >
                    {SPEEDS.map((speed) => (
                      <option key={speed} value={speed}>
                        {speed}×
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Look
                  <select
                    value={clip.look}
                    onChange={(e) => onClip(clip.uploadId, { look: e.target.value })}
                  >
                    <option value="">Project</option>
                    {looks
                      .filter((look) => look !== "none")
                      .map((look) => (
                        <option key={look} value={look}>
                          {LOOK_LABEL[look] ?? look}
                        </option>
                      ))}
                  </select>
                </label>
                {index > 0 && (
                  <label>
                    In-point
                    <select
                      value={clip.transition}
                      onChange={(e) => onClip(clip.uploadId, { transition: e.target.value })}
                    >
                      <option value="">Project</option>
                      {transitions.map((t) => (
                        <option key={t} value={t}>
                          {TRANSITION_LABEL[t] ?? t}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>

              <footer className="clip-actions">
                <span className="clip-dur">{fmt(clip.duration)}</span>
                <label className="mini-check">
                  <input
                    type="checkbox"
                    checked={clip.mute}
                    onChange={(e) => onClip(clip.uploadId, { mute: e.target.checked })}
                  />
                  mute
                </label>
                <button
                  className="mini-btn"
                  title="Move left"
                  disabled={index === 0}
                  onClick={() => onMove(clip.uploadId, -1)}
                >
                  ◀
                </button>
                <button
                  className="mini-btn"
                  title="Move right"
                  disabled={index === clips.length - 1}
                  onClick={() => onMove(clip.uploadId, 1)}
                >
                  ▶
                </button>
                <button
                  className="mini-btn danger"
                  title="Remove from timeline"
                  onClick={() => onRemove(clip.uploadId)}
                >
                  ✕
                </button>
              </footer>
            </article>
          ))
        )}
      </div>

      <input
        ref={inputRef}
        type="file"
        accept="video/*,audio/*,.mp4,.mov,.m4v,.webm,.mkv,.mp3,.wav,.m4a,.aac,.ogg,.flac,.opus"
        multiple
        hidden
        onChange={(e) => onAdd(e.target.files)}
      />
    </section>
  );
}
