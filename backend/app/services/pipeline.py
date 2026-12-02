from __future__ import annotations

import asyncio
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..models import RenderJob, Upload
from . import beats, captions, clipcache, ffmpeg, planner, render, transcribe
from .planner import ClipSpec, EditPlan, TextOverlay

log = logging.getLogger(__name__)

PRESETS = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}

# Transcribing is the slow part; revisions on the same source reuse the result.
_TRANSCRIPTS: dict[str, dict] = {}
_TRANSCRIPT_CACHE_MAX = 12


@dataclass
class RenderClip:
    spec: ClipSpec
    upload: Upload
    info: ffmpeg.MediaInfo
    role: str
    keeps: list[tuple[float, float]]
    speed: float
    words: list[dict] = field(default_factory=list)
    language: str = "en"
    engine: str = "none"
    silence_cuts: int = 0
    filler_cuts: int = 0
    duration: float = 0.0


async def _set_stage(job_id: str, status: str, stage: str, progress: float, **fields) -> None:
    async with SessionLocal() as session:
        job = await session.get(RenderJob, job_id)
        if not job:
            return
        job.status = status
        job.stage = stage
        job.progress = max(0.0, min(1.0, progress))
        for key, value in fields.items():
            setattr(job, key, value)
        await session.commit()


def _span(start: float, end: float, index: int, count: int) -> float:
    return round(start + (end - start) * (index / max(1, count)), 3)


async def _previous_plan(project_id: str, version: int) -> EditPlan | None:
    async with SessionLocal() as session:
        previous = (
            await session.execute(
                select(RenderJob)
                .where(RenderJob.project_id == project_id, RenderJob.version < version)
                .order_by(RenderJob.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if previous is None or not previous.plan:
        return None
    try:
        return EditPlan.model_validate(previous.plan)
    except Exception:  # noqa: BLE001 - an old plan must not block a new render
        return None


async def _load_uploads(ids: list[str]) -> list[Upload]:
    if not ids:
        return []
    async with SessionLocal() as session:
        rows = (
            (await session.execute(select(Upload).where(Upload.id.in_(ids)))).scalars().all()
        )
    by_id = {row.id: row for row in rows}
    return [
        by_id[uid]
        for uid in ids
        if uid in by_id and by_id[uid].source_path and Path(by_id[uid].source_path).exists()
    ]


async def _transcribe_cached(upload_id: str, source: str, wav: Path) -> dict:
    cache_key = f"{upload_id}:{source}"
    cached = _TRANSCRIPTS.get(cache_key)
    if cached is not None:
        return cached
    result = await transcribe.transcribe(wav)
    # Only cache real model output: the stub has no words and is instant.
    if result.get("engine") == "faster-whisper":
        if len(_TRANSCRIPTS) >= _TRANSCRIPT_CACHE_MAX:
            _TRANSCRIPTS.pop(next(iter(_TRANSCRIPTS)))
        _TRANSCRIPTS[cache_key] = result
    return result


def _resolve_speed(clip_speed: float | None, plan_speed: float | None) -> float:
    speed = float(clip_speed or 1.0)
    if abs(speed - 1.0) < 1e-3 and plan_speed:
        speed = float(plan_speed)
    return max(0.25, min(4.0, speed))


def _trim_to_target(clips: list[RenderClip], target: float) -> None:
    """Keep the timeline within the requested length, cutting from the tail."""
    remaining = max(1.0, target)
    kept: list[RenderClip] = []
    for clip in clips:
        if remaining <= 0:
            break
        budget = remaining * clip.speed
        pieces: list[tuple[float, float]] = []
        for start, end in clip.keeps:
            if budget <= 0:
                break
            length = end - start
            if length <= budget:
                pieces.append((start, end))
                budget -= length
            else:
                pieces.append((start, round(start + budget, 3)))
                budget = 0
        if not pieces:
            continue
        clip.keeps = pieces
        kept.append(clip)
        remaining -= sum(e - s for s, e in pieces) / clip.speed
    clips[:] = kept


def _trim_keeps_to(clip: RenderClip, target_output_s: float) -> None:
    """Shorten a clip from the tail so it occupies `target_output_s` seconds."""
    budget = max(0.2, target_output_s) * clip.speed
    kept: list[tuple[float, float]] = []
    for start, end in clip.keeps:
        if budget <= 0:
            break
        length = end - start
        if length <= budget:
            kept.append((start, end))
            budget -= length
        else:
            kept.append((start, round(start + budget, 3)))
            budget = 0
    if kept:
        clip.keeps = kept


async def process_job(job_id: str) -> None:
    """Full pipeline for one render job. Raises on failure; caller marks failed."""
    t0 = time.perf_counter()

    async with SessionLocal() as session:
        job = await session.get(RenderJob, job_id)
        if job is None:
            log.warning("Job %s disappeared before processing", job_id)
            return
        prompt = job.prompt
        seed_raw = job.plan
        project_id = job.project_id
        version = job.version
        fallback_upload_id = job.upload_id

    seed: EditPlan | None = None
    if seed_raw:
        try:
            seed = EditPlan.model_validate(seed_raw)
        except Exception as exc:  # noqa: BLE001
            log.warning("Job %s has an unreadable plan (%s); rebuilding", job_id, exc)
    if version > 1:
        previous = await _previous_plan(project_id, version)
        if seed is None:
            seed = previous
        elif not seed.clips and previous is not None:
            seed.clips = previous.clips
    if seed is None:
        seed = EditPlan()

    clip_ids = [c.upload_id for c in seed.clips] or [fallback_upload_id]
    uploads = await _load_uploads(clip_ids)
    if not uploads:
        raise RuntimeError("The source media is missing — upload a clip or audio file again")

    work = settings.media_path / "work" / job_id
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ probe
    await _set_stage(job_id, "probing", "Reading your media", 0.05)
    infos: dict[str, ffmpeg.MediaInfo] = {}
    assets: list[dict] = []
    for upload in uploads:
        info = await ffmpeg.probe(Path(upload.source_path))
        infos[upload.id] = info
        assets.append(
            {
                "upload_id": upload.id,
                "filename": upload.filename,
                "kind": info.kind,
                "duration_s": info.duration_s,
                "width": info.width,
                "height": info.height,
            }
        )

    # ------------------------------------------------------------------- plan
    plan = await planner.build_plan(prompt, seed, assets)
    await _set_stage(job_id, "planning", "Shaping the edit", 0.10, plan=plan.model_dump())
    if not plan.clips:
        raise RuntimeError("No media clips on the timeline")

    if plan.aspect == "source":
        first_video = next(
            (i for i in infos.values() if i.kind == "video" and i.height), None
        )
        width, height = (
            (first_video.width, first_video.height) if first_video else PRESETS["9:16"]
        )
    else:
        width, height = PRESETS.get(plan.aspect, PRESETS["9:16"])
    width, height = max(2, width - width % 2), max(2, height - height % 2)

    by_id = {u.id: u for u in uploads}
    specs = [c for c in plan.clips if c.role not in ("music", "voice")]
    music_clip = next(
        (c for c in plan.clips if c.role == "music" and c.upload_id in by_id), None
    )
    voice_clip = next(
        (c for c in plan.clips if c.role == "voice" and c.upload_id in by_id), None
    )
    if not specs:
        raise RuntimeError("Add a video clip or an audio file I can turn into a waveform")

    # ------------------------------------------------- analyze + edit timeline
    clips: list[RenderClip] = []
    count = len(specs)
    for index, spec in enumerate(specs):
        upload = by_id.get(spec.upload_id)
        info = infos.get(spec.upload_id)
        if upload is None or info is None:
            continue

        start = max(0.0, min(float(spec.trim_start_s or 0.0), max(0.0, info.duration_s - 0.25)))
        end = (
            float(spec.trim_end_s)
            if spec.trim_end_s and float(spec.trim_end_s) > start + 0.2
            else info.duration_s
        )
        end = min(end, info.duration_s)
        if end - start < 0.2:
            start, end = 0.0, max(0.25, info.duration_s)

        clip = RenderClip(
            spec=spec,
            upload=upload,
            info=info,
            role=spec.role,
            keeps=[(start, end)],
            speed=_resolve_speed(spec.speed, plan.speed),
        )

        silences: list[tuple[float, float]] = []
        words: list[dict] = []
        if info.has_audio:
            await _set_stage(
                job_id,
                "transcribing",
                f"Listening to clip {index + 1}/{count}",
                _span(0.14, 0.36, index, count),
            )
            wav = work / f"audio-{index:02d}.wav"
            await ffmpeg.extract_audio(Path(upload.source_path), wav, start, end - start)
            data = await _transcribe_cached(spec.upload_id, str(upload.source_path), wav)
            clip.engine = str(data.get("engine") or "none")
            clip.language = str(data.get("language") or "en")
            words = [
                {
                    **word,
                    "start": round(float(word["start"]) + start, 3),
                    "end": round(float(word["end"]) + start, 3),
                }
                for word in (data.get("words") or [])
                if float(word.get("start", 0)) + start < end
            ]
            if plan.remove_silence:
                await _set_stage(
                    job_id,
                    "transcribing",
                    f"Detecting dead air in clip {index + 1}",
                    _span(0.36, 0.44, index, count),
                )
                raw = await ffmpeg.detect_silence(wav, min_ms=plan.silence_min_ms)
                silences = [
                    (max(start, s + start), min(end, e + start)) for s, e in raw
                ]
        clip.words = words

        filler_ranges = [
            (float(w["start"]), float(w["end"]))
            for w in words
            if plan.remove_fillers and transcribe.is_filler(str(w.get("w", "")), clip.language)
        ]
        clip.silence_cuts = len(silences)
        clip.filler_cuts = len(filler_ranges)

        keeps = captions.keep_intervals(
            end,
            silences=silences,
            filler_ranges=filler_ranges,
            remove_silence=plan.remove_silence and info.has_audio,
            remove_fillers=plan.remove_fillers and bool(words),
            pad_ms=plan.pad_ms,
            target_duration_s=None,
        )
        clipped = captions.merge_intervals(
            [
                (max(start, s), min(end, e))
                for s, e in keeps
                if min(end, e) - max(start, s) > 0.12
            ],
            gap=0.02,
        )
        clip.keeps = clipped or [(start, end)]
        clips.append(clip)

    if not clips:
        raise RuntimeError("None of the timeline clips could be read")

    if plan.target_duration_s:
        _trim_to_target(clips, float(plan.target_duration_s))

    # -------------------------------------------------------- music and voice
    # Resolved before the beat stage: the music bed is what the cuts lock to.
    user_music = Path(by_id[music_clip.upload_id].source_path) if music_clip else None
    bundled_music = planner.music_path(plan)
    music_file = user_music or bundled_music
    voice_file = Path(by_id[voice_clip.upload_id].source_path) if voice_clip else None
    music_gain = float(plan.music.gain_db)
    if music_clip and abs(float(music_clip.volume_db)) > 0.05:
        music_gain = float(music_clip.volume_db)
    voice_gain = float(voice_clip.volume_db) if voice_clip else 0.0

    transitions: list[tuple[str, float]] = [("cut", 0.0)]
    for index, clip in enumerate(clips):
        if index == 0:
            continue
        kind = (clip.spec.transition_in or plan.transition or "cut").strip().lower()
        if kind not in render.XFADE:
            kind = "cut"
        seconds = float(clip.spec.transition_s or plan.transition_s or 0.45)
        transitions.append((kind, max(0.1, min(1.5, seconds))))

    # -------------------------------------------------------------- beat sync
    beat_stats: dict = {"beat_sync": bool(plan.beat_sync), "bpm": None, "cuts_on_beat": 0}
    if plan.beat_sync and len(clips) > 1 and music_file is not None:
        await _set_stage(job_id, "planning", "Locking the cuts to the beat", 0.46)
        estimates = [round(sum(e - s for s, e in c.keeps) / c.speed, 3) for c in clips]
        grid = await beats.analyze(Path(music_file), work, sum(estimates) + 2)
        if grid is not None:
            snapped, snapped_info = beats.quantize_cuts(estimates, transitions, grid)
            for index, (clip, target) in enumerate(zip(clips, snapped)):
                if target < estimates[index] - 0.005:
                    _trim_keeps_to(clip, target)
            beat_stats = {
                "beat_sync": True,
                "bpm": grid.bpm,
                "cuts_on_beat": int(snapped_info["cuts_on_beat"]),
                "cuts_skipped": int(snapped_info["cuts_skipped"]),
                "beat_confidence": grid.confidence,
            }
            log.info(
                "Job %s beat grid: %.1f BPM, %d/%d cuts snapped",
                job_id,
                grid.bpm,
                snapped_info["cuts_on_beat"],
                max(0, len(clips) - 1),
            )

    # ------------------------------------------------------------- normalize
    norm_paths: list[Path] = []
    cache_hits = cache_misses = 0
    for index, clip in enumerate(clips):
        look = clip.spec.look or plan.look
        audiogram = clip.role == "audiogram"
        source = Path(clip.upload.source_path)
        digest = clipcache.signature(
            source=source,
            keeps=clip.keeps,
            speed=clip.speed,
            look=look,
            mute=clip.spec.mute,
            volume_db=clip.spec.volume_db,
            canvas=(width, height),
            zoom=plan.punch_zoom,
            audiogram=audiogram,
        )
        built = clipcache.lookup(digest)
        if built is not None:
            cache_hits += 1
            stage = f"Reusing clip {index + 1}/{len(clips)}"
        else:
            cache_misses += 1
            stage = f"Building clip {index + 1}/{len(clips)}"
        await _set_stage(
            job_id, "rendering", stage, _span(0.46, 0.68, index, len(clips))
        )

        if built is None:
            rendered = work / f"norm-{index:02d}.mp4"
            await render.normalize_clip(
                src=source,
                dst=rendered,
                keeps=clip.keeps,
                speed=clip.speed,
                look=look,
                mute=clip.spec.mute,
                volume_db=clip.spec.volume_db,
                canvas=(width, height),
                info=clip.info,
                zoom=plan.punch_zoom,
                audiogram=audiogram,
                work=work,
            )
            built = clipcache.store(digest, rendered)

        clip.duration = round((await ffmpeg.probe(built)).duration_s, 3)
        norm_paths.append(built)

    if cache_hits:
        log.info(
            "Job %s reused %d/%d normalized clips",
            job_id,
            cache_hits,
            len(clips),
        )

    # ------------------------------------------------------------------ join
    await _set_stage(
        job_id,
        "rendering",
        "Joining clips" if len(clips) > 1 else "Rendering the cut",
        0.70,
    )
    durations = [c.duration for c in clips]
    joined = work / "joined.mp4"
    total = await render.join_clips(norm_paths, transitions, durations, joined, work)
    offsets, steps, _ = render.plan_join(durations, transitions)

    # -------------------------------------------------------------- captions
    words_global: list[dict] = []
    for index, clip in enumerate(clips):
        timeline = captions.Timeline(clip.keeps)
        for word in timeline.map_words(clip.words):
            words_global.append(
                {
                    "w": word["w"],
                    "start": round(offsets[index] + word["start"] / clip.speed, 3),
                    "end": round(offsets[index] + word["end"] / clip.speed, 3),
                }
            )
    words_global.sort(key=lambda w: w["start"])
    words_global = [w for w in words_global if w["start"] < total]

    overlays: list[TextOverlay] = []
    if plan.hook_title:
        overlays.append(
            TextOverlay(
                text=plan.hook_title,
                start_s=0.0,
                end_s=min(3.2, total),
                position="center",
                style="title",
            )
        )
    for overlay in plan.overlays:
        if not overlay.text.strip() or overlay.start_s >= total:
            continue
        overlays.append(
            overlay.model_copy(
                update={
                    "start_s": max(0.0, overlay.start_s),
                    "end_s": min(max(overlay.end_s, overlay.start_s + 0.4), total),
                }
            )
        )

    has_captions = plan.captions.enabled and bool(words_global)
    cues = (
        captions.group_into_cues(words_global, max_words=plan.captions.max_words_per_cue)
        if has_captions
        else []
    )
    graphics: Path | None = None
    if cues or overlays:
        graphics = captions.write_ass(
            cues, work / "graphics.ass", plan.captions, width, height, overlays=overlays
        )

    # --------------------------------------------------------------- compose
    await _set_stage(job_id, "rendering", "Captions, grade and audio", 0.84)
    out_path = settings.media_path / "renders" / f"{job_id}.mp4"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    await render.compose(
        joined=joined,
        dst=out_path,
        graphics=graphics,
        music=music_file,
        music_gain_db=music_gain,
        voice=voice_file,
        voice_gain_db=voice_gain,
        total_s=total,
        work=work,
        duck=plan.music.ducking,
    )

    # -------------------------------------------------------------- thumbnail
    await _set_stage(job_id, "rendering", "Making the thumbnail", 0.94)
    thumb_path = settings.media_path / "thumbs" / f"{job_id}.jpg"
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        await ffmpeg.make_thumbnail(
            out_path, thumb_path, at_s=min(1.2, max(min(total, 3.0) / 3, 0.1))
        )
    except ffmpeg.FFmpegError as exc:  # a missing thumb must not fail the render
        log.warning("Thumbnail failed for %s: %s", job_id, exc)
        thumb_path = None  # type: ignore[assignment]

    engines = sorted({c.engine for c in clips if c.engine and c.engine != "none"})
    stats = {
        "source_duration_s": round(sum(c.info.duration_s for c in clips), 2),
        "output_duration_s": round(total, 2),
        "removed_s": round(max(0.0, sum(c.info.duration_s for c in clips) - total), 2),
        "kept_segments": sum(len(c.keeps) for c in clips),
        "silence_cuts": sum(c.silence_cuts for c in clips),
        "filler_cuts": sum(c.filler_cuts for c in clips),
        "clips": len(clips),
        "transitions": [kind for kind, _ in steps if kind != "cut"],
        "clip_cache": {"hits": cache_hits, "misses": cache_misses},
        **beat_stats,
        "look": plan.look,
        "captions": len(cues),
        "overlays": len(overlays),
        "transcript_engine": ", ".join(engines) if engines else "none",
        "width": width,
        "height": height,
        "music": (
            music_clip.label
            if music_clip
            else (plan.music.track if bundled_music is not None else None)
        ),
        "voiceover": voice_file is not None,
        "audio_only": all(not c.info.has_video for c in clips),
        "render_ms": int((time.perf_counter() - t0) * 1000),
    }

    transcript_payload = {
        "engine": stats["transcript_engine"],
        "language": clips[0].language if clips else "en",
        "words": transcribe.word_level_payload(words_global),
        "segments": [],
        "silences": [],
    }

    await _set_stage(
        job_id,
        "done",
        "Ready",
        1.0,
        output_path=str(out_path),
        thumb_path=str(thumb_path) if thumb_path else None,
        duration_s=round(total, 3),
        transcript=transcript_payload,
        stats=stats,
        finished_at=datetime.now(timezone.utc),
        error=None,
    )

    shutil.rmtree(work, ignore_errors=True)
    log.info("Job %s finished in %.1fs -> %s", job_id, time.perf_counter() - t0, out_path)


async def fail_job(job_id: str, message: str) -> None:
    await _set_stage(
        job_id,
        "failed",
        "Failed",
        0.0,
        error=message[:2000],
        finished_at=datetime.now(timezone.utc),
    )


async def _run_guarded(job_id: str) -> None:
    try:
        await process_job(job_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never kill the worker loop
        log.exception("Job %s failed", job_id)
        detail = str(exc)
        if isinstance(exc, ffmpeg.FFmpegError) and exc.stderr:
            detail = f"{exc}: {exc.stderr}"
        await fail_job(job_id, detail)
