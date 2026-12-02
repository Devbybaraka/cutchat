"""On-disk cache of normalized timeline clips.

A revision usually changes one thing: the look, one clip's in-point, a caption
preset. Re-encoding every clip for that is the slowest part of a render, so each
normalized clip is stored under a digest of everything that affects its pixels
and samples. A revision that leaves a clip untouched reuses the previous encode.

The digest covers the source file's identity (path, size, mtime), the trim
segments, speed, look, mute/volume, canvas, zoom and the audiogram flag. Bump
`VERSION` whenever `render.normalize_clip` changes what it produces for the
same inputs — that invalidates every stale file in one go.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from ..config import settings

VERSION = 1
MAX_FILES = 80


def _root() -> Path:
    return settings.media_path / "cache" / "clips"


def signature(
    *,
    source: Path,
    keeps: list[tuple[float, float]],
    speed: float,
    look: str | None,
    mute: bool,
    volume_db: float,
    canvas: tuple[int, int],
    zoom: bool,
    audiogram: bool,
) -> str:
    """Stable digest for one normalized clip. Missing source files do not cache."""
    stat = Path(source).stat()
    payload = {
        "v": VERSION,
        "src": str(Path(source).resolve()),
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "keeps": [(round(float(s), 3), round(float(e), 3)) for s, e in keeps],
        "speed": round(float(speed or 1.0), 4),
        "look": (look or "none").strip().lower(),
        "mute": bool(mute),
        "volume_db": round(float(volume_db or 0.0), 2),
        "canvas": [int(canvas[0]), int(canvas[1])],
        "zoom": bool(zoom),
        "audiogram": bool(audiogram),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:24]


def lookup(digest: str) -> Path | None:
    path = _root() / f"{digest}.mp4"
    try:
        if path.is_file() and path.stat().st_size > 1024:
            os.utime(path, None)  # keep recently used clips out of the prune
            return path
    except OSError:
        return None
    return None


def store(digest: str, rendered: Path) -> Path:
    """Move a freshly rendered clip into the cache and return its final path.

    Falls back to the temporary file when the move fails, so a cache problem can
    never fail a render.
    """
    root = _root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        destination = root / f"{digest}.mp4"
        os.replace(rendered, destination)
    except OSError:
        return rendered
    prune()
    return destination


def prune(keep: set[str] | None = None) -> int:
    """Delete the oldest cached clips beyond `MAX_FILES`. Returns how many went."""
    root = _root()
    try:
        files = [p for p in root.glob("*.mp4") if p.is_file()]
    except OSError:
        return 0
    if len(files) <= MAX_FILES:
        return 0
    keep_names = keep or set()
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for path in files[MAX_FILES:]:
        if path.name in keep_names:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed
