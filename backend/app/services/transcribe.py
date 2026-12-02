from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from ..config import settings

log = logging.getLogger(__name__)

_MODEL = None
_MODEL_KEY: str | None = None

# Languages we flag fillers for. Whisper sometimes keeps these as words.
FILLERS = {
    "en": {
        "um", "umm", "uh", "uhh", "erm", "er", "ah", "ahh", "mm", "hmm", "mhm",
        "like", "basically", "actually", "literally", "you know", "i mean",
        "sort of", "kind of", "right", "okay so", "so yeah",
    },
    "es": {"eh", "em", "este", "bueno", "pues", "o sea", "digamos"},
    "fr": {"euh", "ben", "bah", "genre", "voilà", "du coup"},
}

_WORD = re.compile(r"[a-z']+")


def _normalize(token: str) -> str:
    return "".join(_WORD.findall(token.lower()))


def is_filler(text: str, lang: str = "en") -> bool:
    cleaned = _normalize(text)
    if not cleaned:
        return False
    return cleaned in FILLERS.get(lang, FILLERS["en"])


def _load_model():
    """Load faster-whisper lazily; returns None when the package is absent."""
    global _MODEL, _MODEL_KEY
    key = f"{settings.whisper_model}/{settings.whisper_device}/{settings.whisper_compute_type}"
    if _MODEL is not None and _MODEL_KEY == key:
        return _MODEL
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:  # noqa: BLE001 - optional heavy dependency
        log.warning("faster-whisper unavailable (%s); using stub transcript.", exc)
        return None

    log.info("Loading faster-whisper model %s", key)
    _MODEL = WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )
    _MODEL_KEY = key
    return _MODEL


def _transcribe_sync(wav: Path) -> dict:
    model = _load_model()
    if model is None:
        return {"engine": "stub", "language": "en", "words": [], "segments": []}

    segments, info = model.transcribe(
        str(wav),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        beam_size=5,
    )

    words: list[dict] = []
    segs: list[dict] = []
    for seg in segments:
        segs.append(
            {
                "start": round(seg.start, 3),
                "end": round(seg.end, 3),
                "text": seg.text.strip(),
            }
        )
        for w in seg.words or []:
            token = w.word.strip()
            if not token:
                continue
            words.append(
                {
                    "w": token,
                    "start": round(w.start, 3),
                    "end": round(max(w.end, w.start + 0.02), 3),
                    "prob": round(float(getattr(w, "probability", 0.0) or 0.0), 3),
                }
            )

    return {
        "engine": "faster-whisper",
        "language": getattr(info, "language", "en"),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
        "words": words,
        "segments": segs,
    }


async def transcribe(wav: Path) -> dict:
    """Blocking model inference off the event loop."""
    return await asyncio.to_thread(_transcribe_sync, wav)


def word_level_payload(words: list[dict]) -> list[dict]:
    """Compact word-level JSON handed to the frontend preview."""
    return [{"w": w["w"], "start": w["start"], "end": w["end"]} for w in words]
