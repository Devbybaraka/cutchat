from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from ..config import settings

log = logging.getLogger(__name__)

CaptionPreset = Literal["kinetic_yellow", "kinetic_white", "karaoke_pill", "minimal"]
Aspect = Literal["9:16", "1:1", "16:9", "source"]
ClipRole = Literal["auto", "main", "broll", "audiogram", "voice", "music"]

LOOK_NAMES = ["none", "cinematic", "warm", "cool", "vivid", "mono", "vintage"]
TRANSITION_NAMES = ["cut", "fade", "dissolve", "slide", "wipe", "circle", "dip"]


class CaptionStyle(BaseModel):
    enabled: bool = True
    preset: CaptionPreset = "kinetic_yellow"
    highlight_color: str = "#FFE600"
    uppercase: bool = True
    max_words_per_cue: int = 3
    font_size: int = 86
    position: Literal["bottom", "center", "top"] = "center"


class MusicStyle(BaseModel):
    enabled: bool = False
    track: str | None = None
    gain_db: float = -16.0
    ducking: bool = True


class ClipSpec(BaseModel):
    """One lane of the timeline: a video clip or an audio file."""

    upload_id: str
    kind: Literal["auto", "video", "audio"] = "auto"
    role: ClipRole = "auto"
    label: str = ""
    duration_s: float | None = None
    trim_start_s: float = 0.0
    trim_end_s: float | None = None
    speed: float = 1.0
    mute: bool = False
    volume_db: float = 0.0
    look: str | None = None
    transition_in: str | None = None
    transition_s: float | None = None


class TextOverlay(BaseModel):
    """Burned-in text: a hook title, a lower third or a caption card."""

    text: str
    start_s: float = 0.0
    end_s: float = 2.8
    position: Literal["top", "center", "bottom"] = "center"
    style: Literal["title", "subtitle", "tag"] = "title"
    color: str = "#FFFFFF"


class EditPlan(BaseModel):
    aspect: Aspect = "9:16"
    remove_fillers: bool = True
    remove_silence: bool = True
    silence_min_ms: int = 650
    pad_ms: int = 90
    punch_zoom: bool = False
    target_duration_s: int | None = None
    look: str = "none"
    beat_sync: bool = True
    transition: str = "cut"
    transition_s: float = 0.45
    speed: float = 1.0
    hook_title: str | None = None
    overlays: list[TextOverlay] = Field(default_factory=list)
    clips: list[ClipSpec] = Field(default_factory=list)
    captions: CaptionStyle = Field(default_factory=CaptionStyle)
    music: MusicStyle = Field(default_factory=MusicStyle)
    summary: str = ""


ASPECT_WORDS = {
    "9:16": ("9:16", "vertical", "tiktok", "reel", "shorts", "portrait", "story"),
    "16:9": ("16:9", "landscape", "youtube", "wide", "horizontal"),
    "1:1": ("1:1", "square", "instagram feed"),
}

MUSIC_WORDS = {
    "lofi": ("lofi", "lo-fi", "chill", "calm", "soft music"),
    "energetic": ("energetic", "upbeat", "hype", "fast music", "edm", "trap"),
    "cinematic": ("cinematic", "epic", "dramatic music"),
}

LOOK_WORDS = {
    "cinematic": ("cinematic", "movie look", "film look", "moody", "teal and orange"),
    "warm": ("warm look", "golden hour", "sunset tone", "cozy colors"),
    "cool": ("cool look", "cold tone", "blue tone", "icy"),
    "vivid": ("vivid", "vibrant", "saturated", "punchy colors"),
    "mono": ("black and white", "black & white", "b&w", "monochrome", "grayscale", "greyscale"),
    "vintage": ("vintage", "retro look", "vhs", "film grain", "old school"),
}

TRANSITION_WORDS = {
    "dip": ("dip to black", "fade to black", "dip"),
    "circle": ("circle transition", "iris"),
    "wipe": ("wipe",),
    "slide": ("slide transition", "swipe", "whip"),
    "dissolve": ("dissolve",),
    "fade": ("fade between", "crossfade", "cross fade", "smooth transitions", "fade"),
}


def _music_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "assets" / "music"


def available_music() -> dict[str, str]:
    """Track name -> filename. Drop .mp3 files in backend/assets/music/."""
    root = _music_dir()
    if not root.is_dir():
        return {}
    return {
        p.stem.lower(): p.name
        for p in sorted(root.iterdir())
        if p.suffix.lower() in {".mp3", ".m4a", ".wav", ".aac", ".ogg"}
    }


def _pick_quoted(prompt: str) -> str | None:
    match = re.search(
        r"""(?:title|hook|text card|lower third|overlay)\b[^"'“”]{0,24}["'“”]([^"'“”]{2,90})["'“”]""",
        prompt,
        re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def rule_based_plan(prompt: str, base: EditPlan | None = None) -> EditPlan:
    """Deterministic parser so the product works with zero LLM configuration."""
    p = prompt.lower()
    plan = (base or EditPlan()).model_copy(deep=True)
    notes: list[str] = []

    for aspect, words in ASPECT_WORDS.items():
        if any(w in p for w in words):
            plan.aspect = aspect  # type: ignore[assignment]
            notes.append(f"framed at {aspect}")
            break

    if re.search(r"\b(no|remove|drop|cut|kill|delete)\b.*\b(silence|dead air|pauses?|gaps?)\b", p) or "boring" in p or "tighten" in p:
        plan.remove_silence = True
        notes.append("trimmed dead air")
    if re.search(r"\bkeep\b.*\b(pauses?|silence|breaths?)\b", p):
        plan.remove_silence = False
        notes.append("kept natural pauses")
    if re.search(r"\b(filler|um|uh|filler words?)\b", p) or "cut the boring parts" in p:
        plan.remove_fillers = True
        notes.append("removed filler words")
    if "keep" in p and "filler" in p:
        plan.remove_fillers = False

    if re.search(r"\b(no|without|remove|hide|turn off)\b.*\b(subtitles?|captions?)\b", p):
        plan.captions.enabled = False
        notes.append("captions off")
    elif re.search(r"\b(captions?|subtitles?|text|subtitle)\b", p):
        plan.captions.enabled = True
        if any(w in p for w in ("yellow", "#ffe600", "highlight")):
            plan.captions.preset = "kinetic_yellow"
            plan.captions.highlight_color = "#FFE600"
            notes.append("kinetic yellow captions")
        elif any(w in p for w in ("minimal", "clean", "simple")):
            plan.captions.preset = "minimal"
            notes.append("minimal captions")
        elif any(w in p for w in ("white", "bold", "big")):
            plan.captions.preset = "kinetic_white"
            notes.append("bold white captions")
        else:
            notes.append("word-synced captions")

    for look, words in LOOK_WORDS.items():
        if any(w in p for w in words):
            plan.look = look
            notes.append(f"{look} look")
            break

    for transition, words in TRANSITION_WORDS.items():
        if any(w in p for w in words):
            plan.transition = transition
            plan.transition_s = 0.6 if transition in ("fade", "dissolve") else 0.45
            notes.append(f"{transition} transitions")
            break

    if (
        re.search(r"\b(no|without|skip|off|free|don'?t)\b[^.]{0,24}\b(beat|rhythm|bpm)", p)
        or "free cuts" in p
        or "not on the beat" in p
    ):
        plan.beat_sync = False
        notes.append("cuts left free")
    elif any(
        w in p
        for w in (
            "beat",
            "rhythm",
            "bpm",
            "in time with the music",
            "synced to the music",
            "music synced",
        )
    ):
        plan.beat_sync = True
        notes.append("cuts on the beat")

    if re.search(r"\b(mute|silence|remove|kill)\b.*\b(original|source|camera)\b.*\b(audio|sound)\b", p):
        for clip in plan.clips:
            clip.mute = True
        notes.append("original audio muted")

    if any(w in p for w in ("voiceover", "voice over", "narration", "narrate")):
        for clip in plan.clips:
            if clip.role in ("auto", "audiogram", "music"):
                clip.role = "voice"
        notes.append("audio used as voiceover")
    elif any(w in p for w in ("audiogram", "waveform", "visualizer", "spectrogram")):
        for clip in plan.clips:
            if clip.role in ("auto", "voice", "music"):
                clip.role = "audiogram"
        notes.append("audio drawn as a waveform")
    elif any(w in p for w in ("background music", "as the music", "music bed")) and plan.clips:
        for clip in plan.clips:
            if clip.role in ("auto", "voice"):
                clip.role = "music"
        notes.append("audio used as the music bed")

    speed_match = re.search(r"\b(\d+(?:\.\d+)?)\s*x\b", p)
    if speed_match:
        plan.speed = max(0.25, min(4.0, float(speed_match.group(1))))
        notes.append(f"{plan.speed:g}× speed")
    elif any(w in p for w in ("slow motion", "slow-mo", "slowmo")):
        plan.speed = 0.5
        notes.append("slow motion")
    elif any(w in p for w in ("speed up", "sped up", "fast forward")):
        plan.speed = 1.8
        notes.append("sped up")

    if re.search(r"\b(no|without|remove|mute|kill)\b.*\b(music|soundtrack|bgm)\b", p):
        plan.music.enabled = False
        notes.append("music off")
    else:
        for track, words in MUSIC_WORDS.items():
            if any(w in p for w in words):
                plan.music.enabled = True
                plan.music.track = track
                notes.append(f"{track} music bed")
                break

    if any(w in p for w in ("zoom", "punch in", "dynamic", "punchy")):
        plan.punch_zoom = True
        notes.append("punch-in framing")

    title = _pick_quoted(prompt)
    if title:
        plan.hook_title = title
        notes.append(f"hook title “{title}”")

    m = re.search(r"\b(?:under|to|max(?:imum)?|shorter than)\s*(\d{1,2})\s*(s|sec|secs|seconds)\b", p)
    if m:
        plan.target_duration_s = max(5, int(m.group(1)))
        notes.append(f"target {plan.target_duration_s}s")

    m = re.search(r"\bmake it (\d{1,2})\s*(s|sec|secs|seconds)\b", p)
    if m:
        plan.target_duration_s = max(5, int(m.group(1)))
        notes.append(f"target {plan.target_duration_s}s")

    plan.summary = ", ".join(dict.fromkeys(notes)) or "re-rendered with the same settings"
    return plan


_SYSTEM = """You convert video editing requests into a JSON edit plan for a CapCut-style editor.
Reply with JSON only, matching this schema:
{
  "aspect": "9:16" | "1:1" | "16:9" | "source",
  "remove_fillers": bool,
  "remove_silence": bool,
  "silence_min_ms": int (200-3000),
  "pad_ms": int (0-500),
  "punch_zoom": bool,
  "target_duration_s": int | null,
  "look": "none" | "cinematic" | "warm" | "cool" | "vivid" | "mono" | "vintage",
  "beat_sync": bool (pull cuts onto the music's beat grid),
  "transition": "cut" | "fade" | "dissolve" | "slide" | "wipe" | "circle" | "dip",
  "transition_s": number (0.1-1.5),
  "speed": number (0.25-4),
  "hook_title": string | null,
  "captions": {
    "enabled": bool,
    "preset": "kinetic_yellow" | "kinetic_white" | "karaoke_pill" | "minimal",
    "highlight_color": "#RRGGBB",
    "uppercase": bool,
    "max_words_per_cue": int (1-8),
    "font_size": int (48-140),
    "position": "bottom" | "center" | "top"
  },
  "music": {"enabled": bool, "track": string | null, "gain_db": number},
  "summary": string (short, user-facing, max 120 chars)
}
Only change what the request asks for; keep every unspecified field as given.
Never invent clip ids: the timeline clips are managed by the app, not by you."""


async def llm_plan(prompt: str, base: EditPlan) -> EditPlan | None:
    if not settings.llm_base_url:
        return None
    url = settings.llm_base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    payload = base.model_dump()
    payload.pop("clips", None)
    body = {
        "model": settings.llm_model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps({"request": prompt, "current_plan": payload})},
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return EditPlan.model_validate_json(content)
    except Exception as exc:  # noqa: BLE001 - planner must never break a render
        log.warning("LLM planner failed, falling back to rules: %s", exc)
        return None


def sync_clips(plan: EditPlan, assets: list[dict]) -> EditPlan:
    """Make `plan.clips` cover exactly the uploaded assets, in order.

    Keeps any per-clip settings the UI already sent (trim, speed, look,
    transition, mute) and fills in the facts only the worker can probe.
    """
    if not assets:
        return plan
    by_id = {a["upload_id"]: a for a in assets}
    order = [c.upload_id for c in plan.clips if c.upload_id in by_id]
    for asset in assets:
        if asset["upload_id"] not in order:
            order.append(asset["upload_id"])

    existing = {c.upload_id: c.model_copy(deep=True) for c in plan.clips}
    has_video = any(by_id[uid]["kind"] == "video" for uid in order)
    resolved: list[ClipSpec] = []

    for index, uid in enumerate(order):
        asset = by_id[uid]
        clip = existing.get(uid) or ClipSpec(upload_id=uid)
        clip.kind = asset["kind"]
        clip.duration_s = asset.get("duration_s")
        if not clip.label:
            clip.label = asset.get("filename") or ""

        if index == 0:
            clip.transition_in = "cut"
        elif not clip.transition_in:
            clip.transition_in = plan.transition

        if clip.transition_s is None:
            clip.transition_s = plan.transition_s

        if asset["kind"] == "audio" and clip.role in ("auto", "main", "broll"):
            clip.role = "music" if has_video else "audiogram"
        if asset["kind"] == "video" and clip.role in ("auto", "audiogram", "voice", "music"):
            clip.role = "main" if index == 0 else "broll"

        resolved.append(clip)

    plan.clips = resolved
    return plan


def _resolve_music(plan: EditPlan) -> EditPlan:
    tracks = available_music()
    if plan.music.enabled and tracks:
        name = (plan.music.track or "").lower()
        chosen = name if name in tracks else next(iter(tracks))
        plan.music.track = chosen
    elif plan.music.enabled and not tracks:
        plan.music.enabled = False
        plan.summary = (plan.summary + " (no music files found)").strip()
    return plan


async def build_plan(
    prompt: str,
    base: EditPlan | None = None,
    assets: list[dict] | None = None,
) -> EditPlan:
    plan = rule_based_plan(prompt, base)
    llm = await llm_plan(prompt, plan)
    if llm is not None:
        # Only fields the model actually returned win; rules keep the rest.
        for key in llm.model_fields_set:
            if key in ("clips", "overlays"):
                continue
            setattr(plan, key, getattr(llm, key))
        if not plan.summary:
            plan.summary = llm.summary or "updated the edit"
    if assets:
        plan = sync_clips(plan, assets)
    return _resolve_music(plan)


def music_path(plan: EditPlan) -> Path | None:
    if not plan.music.enabled or not plan.music.track:
        return None
    tracks = available_music()
    name = tracks.get(plan.music.track.lower())
    return _music_dir() / name if name else None
