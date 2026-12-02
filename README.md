# CutChat — AI chat-to-video editor

Drop in **video clips and audio**, describe the edit in plain English, get a finished vertical short
back.

```
2 phone clips + a voice memo + a lo-fi track
"cut the boring parts, cinematic look, fades between clips, yellow captions, 9:16"
→ transcribe every source → drop dead air + "ums" → arrange the clips → grade + transition
→ 1080×1920 → burn word-synced captions → duck the music → MP4
```

Inspired by Oyacut, with a CapCut-style timeline underneath: trim, speed, looks, transitions, mute,
text overlays and a music/voiceover bed. Chat for the big moves, the timeline for the details.

---

## What it does

| You give it | It gives you |
| ----------- | ------------ |
| One or many video clips (MP4/MOV/MKV/WebM) | A cut, framed, graded timeline joined with hard cuts or transitions |
| Audio files (MP3/WAV/M4A/AAC/OGG/FLAC/Opus) | A waveform audiogram, a music bed, or a voiceover track |
| A sentence ("make it 20 seconds, black and white") | A new version of the edit, keeping the rest of the timeline |
| Timeline controls (trim / speed / look / transition / mute) | Exactly that, rendered by FFmpeg |
| A quoted hook ("add a hook that says \"Wait for it\"") | A burned-in title card over the first seconds |

---

## How you get a video edited

One loop: **put media on the timeline → say what you want (or set the strip) → the worker renders it →
download or revise.** No frame is edited in the browser; the page only uploads sources, queues a job
and shows you the result.

### 1. Run the three pieces

| Piece | Command (from `backend/` unless noted) | Job |
| ----- | -------------------------------------- | --- |
| API | `uvicorn app.main:app --reload --port 8000` | Uploads, chat turns, job status, serves the MP4 |
| Worker | `python -m app.worker` | Claims `queued` jobs and runs FFmpeg |
| Web | `cd frontend && npm run dev` | Chat, timeline, output cards |

If the worker is not running, a job sits at `queued` forever — that is the usual "nothing happens".

### 2. Add your sources

Press **+ Add media** (or the **+** beside the chat box) and pick video and audio files. Each file goes
up in 4 MB chunks, retries dropped parts and resumes after a reload; FFprobe then reads its duration
and dimensions and it appears as a block on the timeline strip. The first clip is `main`, extra video
is appended, and audio becomes a music bed, a voiceover or a waveform (`audiogram`) depending on what
else is on the timeline and what you ask for. Trimming, speed, look, transition, mute and order on the
strip are optional — the chat sentence is enough on its own.

### 3. Say the edit, or press Render edit

Type one sentence and hit Enter, for example:

> cut the boring parts, cinematic look, fades between clips, yellow captions, 9:16

or leave the box alone and press **Render edit** with the strip set up the way you want. Both do the
same thing: `POST /api/projects/:id/chat` with `upload_ids` and a `settings` object. A phrase in the
sentence overrides the matching toolbar value ("make it black and white" beats the **Look** menu).

### 4. The turn answers immediately

The API stores your message, writes a `RenderJob` with status `queued` and a **seed plan** (the
timeline exactly as the UI sees it), and returns the job id. The browser polls `GET /api/jobs/:id`
for `status`, `stage`, `progress` and the final `plan` — the render itself never blocks the request.

### 5. The worker edits the video

The stage text under the card is the pipeline talking:

| Stage you see | What is happening |
| ------------- | ----------------- |
| Reading your media | FFprobe every source: duration, rotation-corrected size, fps, audio stream |
| Shaping the edit | Seed plan + your sentence merged (rules, then optional LLM), clips bound to real assets |
| Listening to clip 1/3… | Audio decoded to 16 kHz mono and transcribed with word timestamps (cached per upload) |
| Detecting dead air in clip 1 | `silencedetect` finds the pauses; filler words come from the transcript |
| Locking the cuts to the beat | The music bed's BPM and phase are found, then each cut is pulled back onto a beat |
| Reusing clip 2/3 | That clip's digest is already in `media/cache/clips` — no re-encode |
| Building clip 2/3 | Trim, speed, look, mute, canvas and waveform rendered, then cached |
| Joining clips | `concat` for hard cuts, `xfade` + `acrossfade` for transitions |
| Captions, grade and audio | ASS captions burned, speech normalised to −16 LUFS, music ducked, H.264 + AAC + faststart |
| Making the thumbnail | One poster frame for the card |
| Ready | `status: done` with the file path and the stats the card shows |

### 6. Take the result

The finished file appears as a card in the **Output** column with a poster, the plan chips (aspect,
look, captions, music, hook) and the numbers (final length, time trimmed, cuts, caption cues,
resolution). **Download MP4** saves it, **Open in new tab** streams it from
`GET /api/jobs/:id/video` with byte-range support.

### 7. Revise instead of starting over

Either use the card's revise box ("make it black and white", "fade between clips") or change the
strip and press **Render edit** again. The new job starts from the previous job's plan, reuses the
cached transcripts, and re-encodes only the clips whose trim/speed/look/canvas actually changed — the
job stats report that as `clip_cache: {hits, misses}`.

### Where it has to run

FFmpeg and the worker live on the host running the backend. The Vercel deployment hosts only the
Next.js frontend, whose `/api/*` is proxied to `BACKEND_URL`; a deployed page therefore needs a
backend host that has FFmpeg **and** a `BACKEND_URL` pointing at it. The default
`http://127.0.0.1:8000` only means "the API on this same computer".

---

## Stack

| Layer     | Choice                                                              |
| --------- | ------------------------------------------------------------------- |
| Frontend  | Next.js 15 (App Router, React 19, TypeScript, plain CSS)            |
| Backend   | FastAPI + SQLAlchemy 2 (async)                                      |
| Database  | PostgreSQL (SQLite fallback for a zero-setup first run)             |
| Media     | FFmpeg / FFprobe, `faster-whisper` for word-level transcription      |
| Queue     | A dedicated worker process polling a `render_jobs` table            |
| Planner   | Deterministic rule parser, optionally refined by any OpenAI-compatible LLM |

---

## Architecture

```
┌────────────────────────────── browser ──────────────────────────────┐
│  Next.js /app                                                        │
│   ChatStudio ── chat turns ──────────────► POST /api/projects/:id/chat│
│        │  Timeline (trim/speed/look/transition)   │                  │
│        │  media bin (clips + audio)               │                  │
│        └── chunked upload (4 MB parts, resume)    │                  │
│             POST /api/uploads                     │                  │
│             PUT  /api/uploads/:id/chunks/:n       │                  │
│             POST /api/uploads/:id/complete        │                  │
└─────────────────────────────┬───────────────────┬──────────────────┘
                              │                   │
                     ┌────────▼───────────────────▼─────────┐
                     │ FastAPI (backend/app/main.py)        │
                     │  uploads.py  chat.py                 │
                     └────────┬─────────────────────────────┘
                              │ writes Upload + RenderJob(queued, seed plan)
                     ┌────────▼─────────┐      ┌──────────────────────┐
                     │   PostgreSQL     │◄─────┤  worker (app/worker) │
                     │ projects/messages│      │  claim → process     │
                     │ uploads/jobs     │      └──────────┬───────────┘
                     └──────────────────┘                 │
                                            ┌─────────────▼─────────────┐
                                            │  pipeline                 │
                                            │  probe → whisper → plan   │
                                            │  → normalize → join       │
                                            │  → grade → captions → mix │
                                            └─────────────┬─────────────┘
                                                          │
                                       media/renders/<job>.mp4
                                                          │
                        GET /api/jobs/:id/video ◄─────────┘
```

The API never blocks on rendering. A chat turn only enqueues a job with a **seed plan** (the
timeline as the UI sees it); the worker probes the media, lets the planner refine the plan, renders,
and writes `status`, `stage` and `progress` back for the UI to poll.

---

## Repository layout

```
.
├── start-local.bat / .ps1 / .sh # one-command local setup + 3 processes
├── docker-compose.yml          # PostgreSQL 16 for local dev
├── .env.example                # every setting, backend + frontend
├── backend
│   ├── requirements.txt        # core (light); Whisper lives in requirements-optional.txt
│   ├── requirements-optional.txt  # faster-whisper: captions + filler removal
│   ├── assets/music/           # drop royalty-free tracks here (optional)
│   ├── scripts/                # bootstrap_env + offline/render verification
│   └── app
│       ├── main.py             # FastAPI app, /api/health
│       ├── config.py           # pydantic-settings
│       ├── db.py               # async engine + session
│       ├── models.py           # Project, Message, Upload, UploadPart, RenderJob
│       ├── schemas.py          # request/response models + EditSettings
│       ├── serializers.py
│       ├── worker.py           # `python -m app.worker`
│       ├── routers
│       │   ├── uploads.py      # chunked, resumable uploads (video + audio)
│       │   └── chat.py         # projects, media bin, chat turns, jobs, media
│       └── services
│           ├── ffmpeg.py       # probe (video/audio), audio extract, silence, thumb
│           ├── transcribe.py   # faster-whisper + filler dictionaries
│           ├── planner.py      # prompt + UI settings → EditPlan (multi-clip)
│           ├── captions.py     # timeline remap, cue grouping, ASS + text overlays
│           ├── render.py       # normalize clips, xfade joins, grade/audio compose
│           ├── clipcache.py    # digest-keyed cache of normalized clips (revision speed)
│           └── pipeline.py     # the orchestrator
└── frontend
    ├── next.config.mjs         # /api proxy → BACKEND_URL
    ├── app/                    # layout, page, globals.css
    ├── components/
    │   ├── ChatStudio.tsx      # chat thread, media bin state, polling, uploads
    │   ├── Timeline.tsx        # CapCut-style strip + toolbar
    │   └── VideoCard.tsx       # preview / download / revise card
    └── lib/
        ├── api.ts              # typed fetch client
        ├── upload.ts           # chunked + resumable uploader
        └── types.ts
```

---

## Quick start (one command)

```bash
start-local.bat                          # Windows: double-click it, or run it from a terminal
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
./start-local.sh                         # Git Bash, macOS, Linux
```

The script is safe to re-run and does the whole first run for you:

1. creates `backend/.venv` and installs `backend/requirements.txt` (the light set — Whisper is optional);
2. writes `backend/.env` and `frontend/.env.local` **if they are missing** — existing files are never touched;
3. runs `npm install` in `frontend/` when `node_modules` is absent;
4. starts all three processes: `uvicorn app.main:app --reload --port 8000`, `python -m app.worker` and
   `npm run dev` on port 3000.

Then open <http://localhost:3000>. On Windows each process gets its own console window — close them
to stop everything. The bash script writes to `.local-logs/{api,worker,web}.log`, and Ctrl+C stops all
three.

**No database setup.** With no `DATABASE_URL` set, the backend uses SQLite at `backend/cutchat.db` and
creates its tables on first start. Point `DATABASE_URL` at Postgres in `backend/.env` whenever you want
the shared setup (see `.env.example`).

**FFmpeg.** Put it on `PATH`, or drop a build inside the repo — the backend looks in `ffmpeg/bin`,
`bin`, `ffmpeg`, `tools/ffmpeg/bin` and `vendor/ffmpeg/bin` before giving up. Without it the app still
boots and uploads work; renders fail at the compose step.

**Captions and filler removal** need the optional Whisper extra (one-off, ~1 GB):

```bash
# Windows
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-optional.txt
# macOS / Linux
backend/.venv/bin/python -m pip install -r backend/requirements-optional.txt
```

Without it the pipeline still trims silence with FFmpeg and burns title cards — it just has no
transcript, so no auto captions. The rest of this section is the manual setup, if you would rather run
the pieces yourself.

---

## Setup

### 0. Prerequisites

- **Node.js 20+** and npm
- **Python 3.11 – 3.13** (3.14 works for the API but `faster-whisper` wheels may lag behind)
- **FFmpeg** on `PATH` (or set `FFMPEG_BIN` / `FFPROBE_BIN` to absolute paths)
  - Windows: `winget install Gyan.FFmpeg` (reopen your terminal)
  - macOS: `brew install ffmpeg`
  - Debian/Ubuntu: `sudo apt install ffmpeg`
  - Needs libass for burned-in captions (full builds have it)
- **PostgreSQL 16** — optional; SQLite is the default and needs nothing

### 1. Database

```bash
docker compose up -d db
```

Tables are created automatically on startup. For schema migrations in a real deployment, add
Alembic — `init_db()` is deliberately the only piece you'd swap out.

**No Docker?** Use SQLite:

```bash
# backend/.env
DATABASE_URL=sqlite+aiosqlite:///./cutchat.db
```

### 2. Backend

```bash
cd backend
python -m venv .venv
source .venv/Scripts/activate      # Windows Git Bash
# source .venv/bin/activate        # macOS / Linux

pip install -r requirements.txt
cp ../.env.example .env            # then edit DATABASE_URL if needed
```

`backend/requirements.txt` is the light set. `faster-whisper` lives in
`backend/requirements-optional.txt` because it pulls in CTranslate2 for a ~1 GB install: skip it and
the pipeline still trims silence and burns text overlays, it just has no transcript and therefore no
auto captions:

```bash
pip install -r requirements.txt
# optional: word-level captions
pip install -r requirements-optional.txt
```

Run the API:

```bash
uvicorn app.main:app --reload --port 8000
```

Run the worker in a **second terminal** (from `backend/`, same venv):

```bash
python -m app.worker
```

Check it:

```bash
curl http://127.0.0.1:8000/api/health
# {"status":"ok","ffmpeg":true,"faster_whisper":true,"llm_planner":false,"music_tracks":[],...}
```

### 3. Frontend

```bash
cd frontend
npm install
cp .env.local.example .env.local   # BACKEND_URL=http://127.0.0.1:8000
npm run dev
```

Open <http://localhost:3000>, add a clip or two plus a voice memo, then either describe the edit or
use the timeline controls and press **Render edit**.

---

## Editor features

### Sources

Every upload is probed and gets a role on the timeline:

| Source | Default role | What it becomes |
| ------ | ------------ | --------------- |
| Video clip | `main` (first) / `broll` | Framed to the canvas, graded, joined in order |
| Audio file, video already on the timeline | `music` | Looped under the edit, ducked with `sidechaincompress` |
| Audio file, no video | `audiogram` | Animated waveform over a gradient, with captions |
| Audio file tagged by prompt ("use this as voiceover") | `voice` | Mixed over the picture, original audio dropped −11 dB |

Landscape sources on a vertical canvas get the standard blurred fill plus a centred, uncropped
picture. Phone clips with a rotation flag are un-rotated before framing.

### Timeline controls (the CapCut part)

| Control | Range | Applies to |
| ------- | ----- | ---------- |
| **In / Out** | seconds | One clip — trims before the cut is built |
| **Speed** | 0.25× – 4× | One clip (`setpts` + chained `atempo`) |
| **Look** | original, cinematic, warm, cool, vivid, B&W, vintage | One clip, defaults to the project look |
| **Transition in** | hard cut, fade, dissolve, slide, wipe, circle, dip to black | Boundaries between clips (`xfade` + `acrossfade`) |
| **Mute** | on/off | One clip's original audio |
| **Reorder / remove** | — | Clip order on the strip |
| **Format** | 9:16, 1:1, 16:9 | Whole project |
| **Captions** | kinetic yellow, bold white, karaoke, minimal, off | Whole project |
| **Music** | any file in `backend/assets/music/` | Whole project, ducked under speech |
| **Punch-in** | on/off | 1.08× crop for a tighter, faster feel |
| **Beat sync** | on/off | Pulls every cut onto the music bed's beat grid |
| **Hook title** | text | Burned in over the first ~3 seconds |

`POST /api/projects/:id/chat` accepts these as a `settings` object, so the UI and the chat share one
render path. The worker still parses the sentence on top: "make it black and white" overrides the
toolbar, "second clip" phrasing etc. is handled by the rules.

### Chat phrases the rule planner understands

| Say | Effect |
| --- | ------ |
| "cut the boring parts" / "remove dead air" / "tighten it" | Silence + filler-word removal per clip |
| "9:16" / "vertical" / "square" / "16:9" | Output canvas |
| "yellow captions" / "white captions" / "minimal captions" / "no captions" | Caption style |
| "cinematic look" / "warm" / "cool" / "vivid" / "black and white" / "vintage" | Colour grade |
| "fade between clips" / "dissolve" / "slide" / "wipe" / "dip to black" | Transitions |
| "slow motion" / "speed up" / "2x" | Speed |
| "lofi" / "upbeat" / "cinematic music" / "no music" | Music bed from `assets/music/` |
| "voiceover" / "narration" | Uploaded audio becomes a voice track |
| "audiogram" / "waveform" / "visualizer" | Audio becomes a waveform video |
| "add a hook that says \"Wait for it\"" | Title overlay |
| "make it 20 seconds" | Target length (cuts from the tail) |
| "punch in" / "dynamic" | 1.08× zoom |
| "cut to the beat" / "on the beat" / "in time with the music" | Beat-synced cuts (already on when a music bed exists) |
| "free cuts" / "no beat sync" | Leaves cut points where the trims put them |

Set `LLM_BASE_URL` / `LLM_API_KEY` to let any OpenAI-compatible model refine the plan; every field it
returns is validated, and rules keep the safe defaults if the call fails.

---

## How the pipeline works

`backend/app/services/pipeline.py` orchestrates every render.

1. **Probe** — every source: duration, dimensions (rotation-corrected), fps, streams, `kind`.
2. **Plan** — the seed plan from the UI is merged with the prompt (rules, then optional LLM), and
   `sync_clips()` binds the clip list to the probed assets, filling kinds, durations and roles.
3. **Analyze** — each clip's audio is decoded to 16 kHz mono WAV and transcribed with
   `faster-whisper` (`word_timestamps=True`, VAD). Results are cached per upload, so revising a
   timeline does not re-transcribe it.
4. **Find dead air** — `ffmpeg -af silencedetect=noise=-32dB:d=0.65` per clip, independent of
   Whisper.
5. **Build each clip's edit** — start from the clip's in/out window, subtract silences and filler
   words, pad the kept segments. The words are remapped onto the kept timeline.
6. **Beat sync** — `services/beats.py` decodes the music bed and finds its pulse: log-energy onset
   envelope → autocorrelation for the tempo octave → fine period/phase search → beat grid. Each cut
   is then pulled back onto the nearest beat by shortening the clip before it (clips are never
   lengthened, and a cut that would cost more than 30% of its clip is left alone). The stage is
   skipped when there is no music bed or the track has no clear pulse.
7. **Normalize** — one FFmpeg pass per clip renders it onto the canvas (scale/blur-fill, 30 fps,
   yuv420p, stereo 48 kHz AAC, silent audio if the clip has none), applying trim, speed, look and
   mute. Audio-only clips are drawn as an animated waveform (`showwaves`, `sqrt` scaling) over an
   animated `gradients` background. The result is cached on disk under a digest of the clip's
   source, trim, speed, look, volume, canvas and zoom, so a revision that leaves a clip alone
   reuses the previous encode instead of re-rendering it (`clip_cache` in the job stats).
8. **Join** — hard cuts use `concat`; transitions use `xfade` with `acrossfade` on the audio. The
   join planner returns each clip's exact start time, including transition overlaps.
9. **Captions & overlays** — words from every clip are shifted onto the joined timeline, grouped
   into ≤N-word cues and written as ASS with `\kf` karaoke sweeps. Hook/title/tag text goes into the
   same file with dedicated styles.
10. **Compose** — burn the ASS file, `loudnorm` speech to −16 LUFS, mix in the music bed with
    `sidechaincompress` ducking (or a voiceover, which drops the original audio to −11 dB), H.264 +
    AAC with `+faststart`.
11. **Thumbnail** — one frame to `media/thumbs/<job>.jpg`, used as the card poster.

Output is served by `GET /api/jobs/{id}/video` with byte-range support, so the card previews and
downloads without copying the file.

---

## Chunked uploads

Large phone videos drop connections; the protocol is built around that.

| Step | Request | Purpose |
| ---- | ------- | ------- |
| 1 | `POST /api/uploads` `{filename, size_bytes}` | Server picks a 4 MB chunk size, returns `upload_id`, `total_chunks` |
| 2 | `PUT /api/uploads/:id/chunks/:index` (raw bytes) | Store one part. Idempotent — retry the same index freely |
| 3 | `GET /api/uploads/:id` | `received_chunks` + `missing_chunks` for resume |
| 4 | `POST /api/uploads/:id/complete` | Assemble in order, probe, mark `ready` |

The browser side (`frontend/lib/upload.ts`) retries each part up to 5 times with exponential
backoff, skips parts the server already has, and remembers `{uploadId, filename, size, lastModified}`
in `localStorage` — reload the tab, pick the same file, and the upload continues instead of starting
over. Chunks are written to `.tmp` and renamed on completion, so a killed process never leaves a
half-written part.

Audio and video share the same protocol; `/complete` probes with FFprobe and accepts audio-only
files.

---

## API reference

| Method | Path | Description |
| ------ | ---- | ----------- |
| `GET` | `/api/health` | FFmpeg / Whisper / planner availability, looks, transitions, DB target |
| `GET` | `/api/capabilities` | Looks, transition names, bundled music tracks |
| `POST` | `/api/uploads` | Start an upload session |
| `PUT` | `/api/uploads/:id/chunks/:index` | Upload one chunk (raw body) |
| `GET` | `/api/uploads/:id` | Upload status + missing chunks (resume) |
| `POST` | `/api/uploads/:id/complete` | Assemble and validate (video or audio) |
| `POST` | `/api/projects` | Create a project |
| `GET` | `/api/projects` | List recent projects |
| `GET` | `/api/projects/:id` | Project + messages + jobs |
| `GET` | `/api/projects/:id/uploads` | Media bin: ready files with kind, duration, size |
| `POST` | `/api/projects/:id/chat` | Chat turn → render job (`upload_ids`, `job_id` to revise, `settings`) |
| `GET` | `/api/jobs/:id` | Status, progress, stage, plan, stats |
| `GET` | `/api/jobs/:id/video` | Rendered MP4 (range requests supported) |
| `GET` | `/api/jobs/:id/thumb` | Card poster JPEG |
| `POST` | `/api/jobs/:id/retry` | Requeue a failed job |

A chat turn with timeline settings:

```json
{
  "message": "cinematic, fade between clips",
  "upload_ids": ["upload-a", "upload-b", "upload-music"],
  "settings": {
    "aspect": "9:16",
    "look": "cinematic",
    "transition": "fade",
    "transition_s": 0.6,
    "captions_enabled": true,
    "captions_preset": "kinetic_yellow",
    "punch_zoom": true,
    "hook_title": "Wait for it",
    "clips": [
      {"upload_id": "upload-a", "trim_start_s": 1.0, "trim_end_s": 6.0, "look": "warm"},
      {"upload_id": "upload-b", "speed": 1.25, "transition_in": "slide"},
      {"upload_id": "upload-music", "role": "music", "volume_db": -18}
    ]
  }
}
```

Interactive docs: <http://127.0.0.1:8000/docs>

---

## Configuration

Backend (`backend/.env`) — see `.env.example` for the full list.

| Variable | Default | Notes |
| -------- | ------- | ----- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./cutchat.db` | SQLite needs no setup; use `postgresql+asyncpg://cutchat:cutchat@localhost:5432/cutchat` for Postgres |
| `MEDIA_ROOT` | `./media` | Uploads, work dirs, renders, thumbs |
| `FFMPEG_BIN` / `FFPROBE_BIN` | `ffmpeg` / `ffprobe` | Absolute path if not on `PATH` |
| `WHISPER_MODEL` | `small` | `tiny` is ~10× faster; `medium`/`large-v3` are better |
| `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` | `cpu` / `int8` | `cuda` + `float16` on an NVIDIA GPU |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | empty | Any OpenAI-compatible endpoint; empty = rules only |
| `CORS_ORIGINS` | `http://localhost:3000,...` | Only needed if you skip the Next.js proxy |
| `CHUNK_SIZE_BYTES` | 4 MB | Negotiated chunk size |
| `MAX_UPLOAD_BYTES` | 8 GB | Rejected above this |

Frontend (`frontend/.env.local`): `BACKEND_URL` — where `/api/*` is proxied.

Music: drop `.mp3`/`.wav`/`.m4a` files into `backend/assets/music/`. The file stem is the name the
planner looks for (`lofi.mp3` → "add lofi music"). **No audio ships with the repo**, so bundled-music
requests are skipped (and the card says so) until you add a track — uploads still work as music,
voiceover or an audiogram.

---

## Troubleshooting

| Symptom | Fix |
| ------- | --- |
| `/api/health` shows `"ffmpeg": false` | Install FFmpeg and restart the API. Renders fail at compose until then |
| Job stuck in `queued` | The worker is not running: `python -m app.worker` in `backend/` |
| `"faster_whisper": false` | Pipeline still trims silence and burns title cards, but no transcript → no auto captions. `pip install faster-whisper` |
| Upload rejected with 415 | Video: MP4/MOV/M4V/MKV/WebM. Audio: MP3/WAV/M4A/AAC/OGG/FLAC/Opus |
| Job fails with `No such filter: 'ass'` | Your FFmpeg build lacks libass. Use a full build (Gyan on Windows, `brew`/`apt` elsewhere) |
| Job fails with `xfade` / `acrossfade` errors | Very short clips (< 0.3 s) cannot carry a transition; the planner falls back to a hard cut, but check the clip's in/out |
| Captions render as boxes | The ASS style asks for Arial. Install `fonts-liberation`/DejaVu on headless Linux, or change `PRESETS` in `services/captions.py` |
| Transition looks like a jump cut | Transition length is capped at half of the shorter neighbour; lengthen the clips or lower `transition_s` |
| Music drowns the speech | Check `gain_db` for that clip (`-18` is a good bed) — ducking needs the speech track, so an audio-only timeline will not duck |
| `ModuleNotFoundError: app` | Run `uvicorn` and `python -m app.worker` from inside `backend/` |
| Upload returns 409 on complete | Parts are missing — the client retries via `GET /api/uploads/:id` |
| CORS errors | You are calling the API directly instead of through the Next.js `/api` proxy; add your origin to `CORS_ORIGINS` |

---

## Verifying your setup

Scripts live in `backend/scripts/` (run them from `backend/` with the venv active):

```bash
# writes backend/.env and frontend/.env.local if they are missing (start-local calls this)
python scripts/bootstrap_env.py

# prompt parsing, silence/filler trimming, timeline remap and ASS output — no FFmpeg needed
python scripts/check_pipeline_math.py

# a real render: builds a synthetic clip, runs the pipeline twice (with and without captions)
python scripts/verify_render.py
```

`verify_render.py` needs a working FFmpeg and writes into `MEDIA_ROOT`. Point it at a scratch
directory if you do not want test artifacts in `backend/media`:

```bash
DATABASE_URL=sqlite+aiosqlite:///../verify.db MEDIA_ROOT=../verify-media python scripts/verify_render.py
```

---

## What this starter deliberately leaves out

Auth and per-user projects, object storage (S3/R2) instead of local disk, a real job broker
(Celery/RQ/SQS) instead of DB polling, Alembic migrations, webhooks/SSE for progress instead of
polling, keyframed animations/bezier speed curves, and cleanup of old renders. The seams are marked:
`RenderJob`/`Upload` rows, the `services/` layer, `render.plan_join()` and `worker.claim_job()`.
