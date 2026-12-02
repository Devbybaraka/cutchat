"""Timeline rendering: normalize clips, join them, then grade/audio/caption.

Every clip is first rendered onto the project canvas (resolution, fps, pixel
format, silent audio if needed). That makes the join stage trivial: hard cuts
use `concat`, transitions use `xfade` / `acrossfade`, and the final compose
pass only has to add captions, text overlays and the audio bed.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import ffmpeg

# Colour grades applied per clip. Keep these cheap: they run on every frame.
LOOKS: dict[str, str] = {
    "none": "",
    "cinematic": "eq=contrast=1.14:saturation=0.92:gamma=0.96,vignette=PI/5",
    "warm": "colorbalance=rs=0.10:gs=0.02:bs=-0.08,eq=saturation=1.14:brightness=0.01",
    "cool": "colorbalance=rs=-0.07:bs=0.10,eq=saturation=1.06",
    "vivid": "eq=contrast=1.16:saturation=1.34",
    "mono": "hue=s=0,eq=contrast=1.18",
    "vintage": "eq=contrast=1.06:saturation=0.82:gamma=0.95,colorbalance=rs=0.05:bs=-0.05,noise=alls=9:allf=t",
}

# Transition name -> xfade transition.
XFADE: dict[str, str] = {
    "cut": "fade",
    "fade": "fade",
    "dissolve": "dissolve",
    "slide": "slideleft",
    "wipe": "wipeleft",
    "circle": "circleopen",
    "dip": "fadeblack",
}

INLINE_GRAPH_LIMIT = 28_000


def look_chain(name: str | None) -> str:
    return LOOKS.get((name or "none").strip().lower(), "")


def atempo_chain(speed: float) -> str:
    """atempo only accepts 0.5–2.0, so long ramps are chained."""
    chain: list[str] = []
    remaining = max(0.25, min(4.0, float(speed or 1.0)))
    while remaining > 2.0:
        chain.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        chain.append("atempo=0.5")
        remaining /= 0.5
    if abs(remaining - 1.0) > 0.01:
        chain.append(f"atempo={remaining:.4f}")
    return ",".join(chain)


def _filter_args(graph: str, work: Path, name: str) -> list[str]:
    if len(graph) <= INLINE_GRAPH_LIMIT:
        return ["-filter_complex", graph]
    # Windows caps a command line near 32k characters; FFmpeg 7.1+ can read
    # the graph from a file with `-/filter_complex`.
    script = work / f"{name}.filtergraph"
    script.write_text(graph, encoding="utf-8")
    return ["-/filter_complex", str(script.resolve())]


async def normalize_clip(
    *,
    src: Path,
    dst: Path,
    keeps: list[tuple[float, float]],
    speed: float,
    look: str | None,
    mute: bool,
    volume_db: float,
    canvas: tuple[int, int],
    info: ffmpeg.MediaInfo,
    zoom: bool,
    audiogram: bool,
    work: Path,
) -> Path:
    """Render one timeline clip onto the project canvas. Returns the file."""
    width, height = canvas
    speed = max(0.25, min(4.0, float(speed or 1.0)))
    kept = sum(e - s for s, e in keeps)
    total = max(0.2, kept / speed)
    expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in keeps)
    if not expr:
        expr = "between(t,0,0.1)"
    grade = look_chain(look)
    tempo = atempo_chain(speed)

    graph: list[str] = []
    args = ["-y", "-i", str(src)]

    def graded(chain: str) -> str:
        return f"{chain},{grade}" if grade else chain

    if audiogram:
        audio = f"[0:a]aselect='{expr}',asetpts=N/SR/TB"
        if tempo:
            audio += f",{tempo}"
        if mute:
            audio += ",volume=0"
        elif abs(volume_db) > 0.05:
            audio += f",volume={volume_db:.2f}dB"
        audio += ",aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
        graph.append(audio + ",asplit=2[a][awave]")
        wave_h = max(2, int(height * 0.34) // 2 * 2)
        # Named colours: `0xRRGGBB` is misread by showwaves on some builds.
        graph.append(
            f"[awave]showwaves=s={width}x{wave_h}:mode=cline:rate=30:scale=sqrt:"
            f"colors=yellow|orange[wv]"
        )
        graph.append(
            f"gradients=s={width}x{height}:r=30:d={total:.3f}:"
            f"c0=0x1d1d29:c1=0x07070a[bgc]"
        )
        graph.append(
            f"[bgc][wv]overlay=(W-w)/2:(H-h)/2,{graded('vignette=PI/8')},format=yuv420p[v]"
        )
    else:
        head = (
            f"[0:v]select='{expr}',setpts=N/FRAME_RATE/TB,fps=30,"
            f"setpts=PTS/{speed:.4f}"
        )
        same = info.height > 0 and abs(info.width / info.height - width / height) < 0.09
        if same:
            zoom_scale = 1.08 if zoom else 1.0
            sw, sh = int(width * zoom_scale), int(height * zoom_scale)
            chain = (
                f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1"
            )
            graph.append(f"{head},{graded(chain)},format=yuv420p[v]")
        else:
            # Landscape source on a vertical canvas: blurred fill, whole frame on top.
            graph.append(f"{head},split=2[vfill][vfit]")
            graph.append(
                f"[vfill]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},gblur=sigma=26,eq=brightness=-0.12[bgv]"
            )
            graph.append(
                f"[vfit]scale={width}:{height}:force_original_aspect_ratio=decrease[fgv]"
            )
            post = "overlay=(W-w)/2:(H-h)/2,setsar=1"
            if zoom:
                zw = max(2, int(width / 1.08) // 2 * 2)
                zh = max(2, int(height / 1.08) // 2 * 2)
                post += f",crop={zw}:{zh},scale={width}:{height}"
            graph.append(f"[bgv][fgv]{graded(post)},format=yuv420p[v]")

        if info.has_audio:
            audio = f"[0:a]aselect='{expr}',asetpts=N/SR/TB"
            if tempo:
                audio += f",{tempo}"
            if mute:
                audio += ",volume=0"
            elif abs(volume_db) > 0.05:
                audio += f",volume={volume_db:.2f}dB"
            audio += ",aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a]"
        else:
            args += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            audio = (
                f"[1:a]atrim=0:{total:.3f},asetpts=N/SR/TB,"
                f"aformat=sample_fmts=fltp:channel_layouts=stereo[a]"
            )
        graph.append(audio)

    graph_text = ";".join(graph)
    args += _filter_args(graph_text, work, dst.stem)
    args += [
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{total:.3f}",
        "-movflags", "+faststart",
        str(Path(dst).resolve()),
    ]
    await ffmpeg.run_ffmpeg(args, cwd=work, timeout=max(600, int(total * 12)))
    return dst


def plan_join(
    durations: list[float],
    transitions: list[tuple[str, float]],
) -> tuple[list[float], list[tuple[str, float]], float]:
    """Where each clip starts in the joined timeline.

    A transition overlaps the two clips by its duration, so later clips start
    earlier than the sum of what came before.
    """
    offsets = [0.0]
    steps: list[tuple[str, float]] = []
    total = float(durations[0]) if durations else 0.0
    for index in range(1, len(durations)):
        kind, wanted = transitions[index] if index < len(transitions) else ("cut", 0.0)
        kind = kind if kind in XFADE else "cut"
        duration = 0.0
        if kind != "cut":
            duration = min(float(wanted or 0.45), durations[index - 1] * 0.5, durations[index] * 0.5)
            if duration < 0.15:
                kind, duration = "cut", 0.0
        if kind == "cut":
            offsets.append(round(total, 4))
            total += durations[index]
        else:
            offsets.append(round(total - duration, 4))
            total += durations[index] - duration
        steps.append((kind, round(duration, 3)))
    return offsets, steps, round(total, 4)


async def join_clips(
    paths: list[Path],
    transitions: list[tuple[str, float]],
    durations: list[float],
    dst: Path,
    work: Path,
) -> float:
    """Join normalized clips with hard cuts and xfade/acrossfade transitions."""
    if len(paths) == 1:
        shutil.copyfile(paths[0], dst)
        return float(durations[0])

    offsets, steps, total = plan_join(durations, transitions)
    graph: list[str] = []
    v_label, a_label = "[0:v]", "[0:a]"
    for index in range(1, len(paths)):
        kind, duration = steps[index - 1]
        out_v, out_a = f"[j{index}v]", f"[j{index}a]"
        if kind == "cut":
            graph.append(
                f"{v_label}{a_label}[{index}:v][{index}:a]concat=n=2:v=1:a=1{out_v}{out_a}"
            )
        else:
            graph.append(
                f"{v_label}[{index}:v]xfade=transition={XFADE[kind]}:"
                f"duration={duration:.3f}:offset={offsets[index]:.3f}{out_v}"
            )
            graph.append(
                f"{a_label}[{index}:a]acrossfade=d={duration:.3f}:c1=tri:c2=tri{out_a}"
            )
        v_label, a_label = out_v, out_a

    args = ["-y"]
    for path in paths:
        args += ["-i", str(Path(path).resolve())]
    args += _filter_args(";".join(graph), work, "join")
    args += [
        "-map", v_label,
        "-map", a_label,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-t", f"{total:.3f}",
        "-movflags", "+faststart",
        str(Path(dst).resolve()),
    ]
    await ffmpeg.run_ffmpeg(args, cwd=work, timeout=max(600, int(total * 12)))
    return total


async def compose(
    *,
    joined: Path,
    dst: Path,
    graphics: Path | None,
    music: Path | None,
    music_gain_db: float,
    voice: Path | None,
    voice_gain_db: float,
    total_s: float,
    work: Path,
    duck: bool = True,
) -> None:
    """Final pass: burn captions/overlays, normalize loudness, mix the bed."""
    args = ["-y", "-i", str(joined.resolve())]
    next_index = 1
    music_index = voice_index = None
    if music is not None:
        args += ["-stream_loop", "-1", "-i", str(Path(music).resolve())]
        music_index = next_index
        next_index += 1
    if voice is not None:
        args += ["-i", str(Path(voice).resolve())]
        voice_index = next_index
        next_index += 1

    graph: list[str] = []
    if graphics is not None:
        graph.append(f"[0:v]ass={graphics.name},format=yuv420p[v]")
    else:
        graph.append("[0:v]format=yuv420p[v]")

    graph.append("[0:a]loudnorm=I=-16:TP=-1.5:LRA=11[sp]")
    current = "[sp]"
    if voice_index is not None:
        graph.append(
            f"[{voice_index}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={voice_gain_db:.1f}dB[vo]"
        )
        graph.append(f"{current}volume=-11dB[bed]")
        graph.append("[bed][vo]amix=inputs=2:duration=first:normalize=0[mix]")
        current = "[mix]"

    if music_index is not None:
        graph.append(
            f"[{music_index}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={music_gain_db:.1f}dB[mus]"
        )
        if duck:
            graph.append(f"{current}asplit=2[mixA][sc]")
            graph.append(
                "[mus][sc]sidechaincompress=threshold=0.02:ratio=6:attack=12:release=300[ducked]"
            )
            graph.append("[mixA][ducked]amix=inputs=2:duration=first:normalize=0[a]")
        else:
            graph.append(f"{current}anull[mixA]")
            graph.append("[mixA][mus]amix=inputs=2:duration=first:normalize=0[a]")
    else:
        graph.append(f"{current}anull[a]")

    args += _filter_args(";".join(graph), work, "compose")
    args += [
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-t", f"{max(0.2, total_s):.3f}",
        "-movflags", "+faststart",
        str(Path(dst).resolve()),
    ]
    await ffmpeg.run_ffmpeg(args, cwd=work, timeout=max(600, int(total_s * 20)))
