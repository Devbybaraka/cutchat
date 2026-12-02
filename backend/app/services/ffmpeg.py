from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..config import settings


class FFmpegError(RuntimeError):
    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr


@dataclass
class MediaInfo:
    duration_s: float
    width: int
    height: int
    has_audio: bool
    has_video: bool
    fps: float
    kind: str  # "video" | "audio"

    @property
    def aspect(self) -> float:
        return (self.width / self.height) if self.height else 0.0


async def run_ffmpeg(
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: int | None = None,
) -> str:
    """Run ffmpeg and return combined stderr. Raises FFmpegError on failure."""
    try:
        proc = await asyncio.create_subprocess_exec(
            settings.ffmpeg_bin,
            *args,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise FFmpegError(
            f"'{settings.ffmpeg_bin}' was not found. Install FFmpeg or set FFMPEG_BIN."
        ) from exc
    try:
        _, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout or settings.ffmpeg_timeout_s
        )
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise FFmpegError(f"ffmpeg timed out after {timeout}s") from exc

    text = stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        tail = "\n".join(text.strip().splitlines()[-8:])
        raise FFmpegError(f"ffmpeg exited with {proc.returncode}", tail)
    return text


def _rotation(video: dict) -> int:
    """Phone clips are often stored landscape with a rotate flag."""
    raw = video.get("tags", {}).get("rotate")
    if raw is None:
        for side in video.get("side_data_list") or []:
            if isinstance(side, dict) and "rotation" in side:
                raw = side["rotation"]
                break
    try:
        return int(float(raw or 0))
    except (TypeError, ValueError):
        return 0


async def probe(path: Path) -> MediaInfo:
    """Read duration / size / streams. Accepts audio-only files too."""
    args = [
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            settings.ffprobe_bin,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise FFmpegError(
            f"'{settings.ffprobe_bin}' was not found. Install FFmpeg or set FFPROBE_BIN."
        ) from exc
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise FFmpegError("ffprobe could not read the file", stderr.decode("utf-8", "replace"))

    data = json.loads(stdout.decode("utf-8", "replace") or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None and audio is None:
        raise FFmpegError("No audio or video stream found in the uploaded file")

    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or (video or audio).get("duration") or 0.0)

    width = height = 0
    fps = 30.0
    if video is not None:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        if _rotation(video) % 180 != 0:
            width, height = height, width
        fps_raw = video.get("avg_frame_rate") or "30/1"
        try:
            num, _, den = fps_raw.partition("/")
            fps = float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            fps = 30.0

    return MediaInfo(
        duration_s=round(duration, 3),
        width=width,
        height=height,
        has_audio=audio is not None,
        has_video=video is not None,
        fps=round(fps or 30.0, 3),
        kind="video" if video is not None else "audio",
    )


async def extract_audio(
    src: Path,
    dst: Path,
    start_s: float = 0.0,
    duration_s: float | None = None,
) -> Path:
    """16 kHz mono PCM — the format Whisper and silencedetect both like."""
    args = ["-y", "-ss", f"{max(0.0, start_s):.3f}", "-i", str(src)]
    if duration_s is not None:
        args += ["-t", f"{max(0.05, duration_s):.3f}"]
    args += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)]
    await run_ffmpeg(args)
    return dst


_SILENCE_START = re.compile(r"silence_start:\s*(-?[0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[0-9.]+)")


async def detect_silence(wav: Path, *, min_ms: int = 400, threshold_db: int = -32) -> list[tuple[float, float]]:
    """Return dead-air ranges using ffmpeg's silencedetect filter."""
    stderr = await run_ffmpeg(
        [
            "-hide_banner",
            "-i",
            str(wav),
            "-af",
            f"silencedetect=noise={threshold_db}dB:d={max(min_ms, 100) / 1000:.3f}",
            "-f",
            "null",
            "-",
        ]
    )
    ranges: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in stderr.splitlines():
        m_start = _SILENCE_START.search(line)
        if m_start:
            pending_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = _SILENCE_END.search(line)
        if m_end and pending_start is not None:
            end = max(pending_start, float(m_end.group(1)))
            if end - pending_start >= min_ms / 1000:
                ranges.append((round(pending_start, 3), round(end, 3)))
            pending_start = None
    return ranges


async def make_thumbnail(src: Path, dst: Path, at_s: float = 1.0) -> None:
    await run_ffmpeg(
        ["-y", "-ss", f"{max(at_s, 0):.2f}", "-i", str(src), "-frames:v", "1", "-q:v", "3", str(dst)]
    )
