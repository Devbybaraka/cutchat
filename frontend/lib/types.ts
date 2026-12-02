export type JobStatus =
  | "queued"
  | "probing"
  | "transcribing"
  | "planning"
  | "rendering"
  | "done"
  | "failed"
  | "canceled";

export interface ClipPlan {
  upload_id: string;
  kind?: string;
  role?: string;
  label?: string;
  duration_s?: number | null;
  trim_start_s?: number;
  trim_end_s?: number | null;
  speed?: number;
  mute?: boolean;
  look?: string | null;
  transition_in?: string | null;
  transition_s?: number | null;
}

export interface EditPlan {
  aspect: string;
  remove_fillers: boolean;
  remove_silence: boolean;
  silence_min_ms: number;
  pad_ms: number;
  punch_zoom: boolean;
  target_duration_s: number | null;
  look?: string;
  beat_sync?: boolean;
  transition?: string;
  transition_s?: number;
  speed?: number;
  hook_title?: string | null;
  overlays?: { text: string; start_s: number; end_s: number; position: string; style: string; color: string }[];
  clips?: ClipPlan[];
  captions: {
    enabled: boolean;
    preset: string;
    highlight_color: string;
    uppercase: boolean;
    max_words_per_cue: number;
    font_size: number;
    position: string;
  };
  music: { enabled: boolean; track: string | null; gain_db: number; ducking?: boolean };
  summary: string;
}

export interface JobStats {
  source_duration_s: number;
  output_duration_s: number;
  removed_s: number;
  kept_segments: number;
  silence_cuts: number;
  filler_cuts: number;
  captions: number;
  transcript_engine: string;
  width: number;
  height: number;
  music: string | null;
  render_ms: number;
  clips?: number;
  transitions?: string[];
  beat_sync?: boolean;
  bpm?: number | null;
  cuts_on_beat?: number;
  cuts_skipped?: number;
  beat_confidence?: number;
  look?: string;
  overlays?: number;
  voiceover?: boolean;
  audio_only?: boolean;
  clip_cache?: { hits: number; misses: number };
}

export interface Job {
  id: string;
  project_id: string;
  upload_id: string;
  version: number;
  prompt: string;
  status: JobStatus;
  progress: number;
  stage: string;
  error: string | null;
  plan: EditPlan | null;
  stats: JobStats | null;
  duration_s: number | null;
  video_url: string | null;
  thumb_url: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  job_id: string | null;
  created_at: string;
}

export interface Project {
  id: string;
  title: string;
  created_at: string;
  messages: Message[];
  jobs: Job[];
}

export interface UploadSession {
  id: string;
  project_id: string | null;
  filename: string;
  size_bytes: number;
  chunk_size: number;
  total_chunks: number;
  received_chunks: number[];
  missing_chunks: number[];
  status: string;
  source_ready: boolean;
  error: string | null;
}

export interface Asset {
  id: string;
  filename: string;
  size_bytes: number;
  duration_s: number;
  width: number;
  height: number;
  kind: "video" | "audio";
  has_audio: boolean;
  created_at: string;
}

export interface ChatTurn {
  message: Message;
  assistant: Message | null;
  job: Job | null;
}

export interface Health {
  status: string;
  ffmpeg: boolean;
  faster_whisper: boolean;
  llm_planner: boolean;
  music_tracks: string[];
  beat_sync?: boolean;
  looks?: string[];
  transitions?: string[];
  database: string;
}

/** One row of the editor timeline (client-side state). */
export interface ClipConfig {
  uploadId: string;
  filename: string;
  kind: "video" | "audio";
  duration: number;
  trimStart: number;
  trimEnd: number;
  speed: number;
  look: string; // "" = use the project look
  transition: string; // "" = use the project transition
  mute: boolean;
}

export interface RenderSettings {
  aspect: "9:16" | "1:1" | "16:9";
  look: string;
  transition: string;
  beatSync: boolean;
  speed: number;
  captionsEnabled: boolean;
  captionsPreset: string;
  musicEnabled: boolean;
  musicTrack: string;
  punchZoom: boolean;
  hookTitle: string;
}
