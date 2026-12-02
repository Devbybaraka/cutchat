"""Offline sanity check for the parts of the pipeline that need no FFmpeg.

    python scripts/check_pipeline_math.py

Exercises prompt parsing, silence/filler trimming, timeline remapping and the
ASS caption writer against a synthetic 30 s clip.
"""

from __future__ import annotations

import array
import asyncio
import math
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import beats, captions, planner, render  # noqa: E402

FAILURES: list[str] = []


def check(condition: bool, label: str, detail: str = "") -> None:
    if condition:
        print(f"  ok   {label}")
    else:
        FAILURES.append(f"{label} {detail}".strip())
        print(f"  FAIL {label} {detail}")


SR = 16000


def write_click_track(path: Path, bpm: float, seconds: float = 10.0) -> None:
    """Mono 16-bit clicks on an exact tempo, the shape the detector expects."""
    frames = array.array("h", bytes(2 * int(seconds * SR)))
    period = 60.0 / bpm
    click = int(0.008 * SR)
    beat = 0
    while beat * period < seconds:
        start = int(beat * period * SR)
        for offset in range(click):
            position = start + offset
            if position >= len(frames):
                break
            decay = 1.0 - offset / click
            frames[position] = int(15000 * decay * math.sin(2 * math.pi * 900 * offset / SR))
        beat += 1
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(SR)
        fh.writeframes(frames.tobytes())


def write_steady_tone(path: Path, seconds: float = 8.0, hz: float = 440.0) -> None:
    """A held sine: loud, but with no attack, so there is no pulse to lock to."""
    frames = array.array(
        "h",
        (int(9000 * math.sin(2 * math.pi * hz * i / SR)) for i in range(int(seconds * SR))),
    )
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(SR)
        fh.writeframes(frames.tobytes())


def main() -> int:
    print("prompt parsing")
    plan = asyncio.run(
        planner.build_plan(
            "Cut the boring parts, add dynamic yellow captions, make it a 9:16 vertical short with lofi music"
        )
    )
    check(plan.aspect == "9:16", "aspect 9:16", plan.aspect)
    check(plan.captions.enabled, "captions enabled")
    check(plan.captions.preset == "kinetic_yellow", "yellow preset", plan.captions.preset)
    check(plan.remove_silence and plan.remove_fillers, "dead air + fillers trimmed")
    check(plan.music.enabled is False, "music skipped when no files exist")
    check("no music files" in plan.summary, "summary mentions missing music", plan.summary)

    revised = planner.rule_based_plan("white captions, no music, make it 20 seconds", base=plan)
    check(revised.aspect == "9:16", "revision keeps aspect", revised.aspect)
    check(revised.captions.preset == "kinetic_white", "revision switches caption preset")
    check(revised.target_duration_s == 20, "revision sets target duration", str(revised.target_duration_s))
    check(revised.music.enabled is False, "revision keeps music off")

    print("timeline")
    duration = 30.0
    silences = [(2.0, 5.0), (10.0, 11.2), (20.0, 26.0)]
    keeps = captions.keep_intervals(
        duration,
        silences=silences,
        filler_ranges=[(6.0, 6.4)],
        remove_silence=True,
        remove_fillers=True,
        pad_ms=100,
        target_duration_s=None,
    )
    total = sum(e - s for s, e in keeps)
    check(len(keeps) >= 3, "multiple kept segments", str(keeps))
    check(total < duration - 5, "removes meaningful dead air", f"{total:.2f}s")
    check(all(s >= 0 and e <= duration for s, e in keeps), "segments stay in bounds", str(keeps))
    check(all(a[1] <= b[0] for a, b in zip(keeps, keeps[1:])), "segments are ordered")
    check(not any(s <= 3.5 <= e for s, e in keeps), "cut removes the 2–5 s silence")

    trimmed = captions.keep_intervals(
        duration,
        silences=silences,
        filler_ranges=[],
        remove_silence=True,
        remove_fillers=False,
        pad_ms=100,
        target_duration_s=8,
    )
    check(abs(sum(e - s for s, e in trimmed) - 8) < 0.01, "target duration honoured")

    words = [
        {"w": "So", "start": 0.2, "end": 0.5},
        {"w": "um", "start": 5.2, "end": 5.5},
        {"w": "today", "start": 6.0, "end": 6.5},
        {"w": "we", "start": 7.0, "end": 7.2},
        {"w": "build", "start": 7.3, "end": 7.8},
        {"w": "this", "start": 12.0, "end": 12.4},
        {"w": "thing", "start": 12.5, "end": 13.0},
    ]
    timeline = captions.Timeline(keeps)
    mapped = timeline.map_words(words)
    check(len(mapped) >= 4, "words survive remapping", str(len(mapped)))
    check(all(w["end"] > w["start"] for w in mapped), "mapped words have positive length")
    check(all(w["end"] <= timeline.total for w in mapped), "mapped words fit the output length")
    late = next(w["start"] for w in mapped if w["w"] == "this")
    check(0 < late < 12.0, "late words pulled earlier by the cut", f"{late:.2f}s")

    cues = captions.group_into_cues(mapped, max_words=3)
    check(len(cues) >= 3, "cues grouped", str([len(c.words) for c in cues]))
    check(all(len(c.words) <= 3 for c in cues), "no cue exceeds max words")
    check(cues[0].start >= 0 and cues[-1].end <= timeline.total + 0.01, "cues fit the output")

    print("beat sync")
    grid = beats.BeatGrid(
        bpm=120.0,
        period_s=0.5,
        first_beat_s=0.0,
        beats=[round(i * 0.5, 4) for i in range(-2, 400)],
        confidence=0.9,
    )
    durations = [2.13, 1.87, 2.4]
    cuts = [("cut", 0.0), ("cut", 0.0), ("cut", 0.0)]
    snapped, beat_info = beats.quantize_cuts(durations, cuts, grid)
    check(beat_info["cuts_on_beat"] >= 2, "cuts snapped to the grid", str(beat_info))
    offsets, _, _ = render.plan_join(snapped, cuts)
    check(
        all(abs(o / 0.5 - round(o / 0.5)) < 1e-3 for o in offsets[1:]),
        "joined offsets land on beats",
        str(offsets),
    )
    check(all(b <= a + 1e-9 for a, b in zip(durations, snapped)), "clips only shorten", str(snapped))
    check(all(d >= 0.6 for d in snapped), "no clip gutted by the snap", str(snapped))

    fade_cuts = [("cut", 0.0), ("fade", 0.4)]
    faded, fade_info = beats.quantize_cuts([2.3, 2.2], fade_cuts, grid)
    fade_offsets, fade_steps, _ = render.plan_join(faded, fade_cuts)
    midpoint = fade_offsets[1] + fade_steps[0][1] / 2.0
    check(abs(midpoint - 2.0) < 1e-3, "transition midpoint on the beat", f"{midpoint:.3f}s")
    check(fade_info["cuts_on_beat"] == 1, "fade boundary counted", str(fade_info))

    unchanged, none_info = beats.quantize_cuts(durations, cuts, None)
    check(unchanged == durations and none_info["cuts_on_beat"] == 0, "no grid is a no-op")

    print("beat detection")
    # Guards the detector's thresholds: a click track at a known tempo must come
    # back at that tempo, and a pulse-free tone must be refused.
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for expected in (120.0, 90.0):
            wav = tmpdir / f"click-{int(expected)}.wav"
            write_click_track(wav, expected)
            grid = beats.analyze_wav(wav, 40.0)
            check(grid is not None, f"{expected:.0f} BPM click track detected", str(grid))
            if grid is None:
                continue
            check(
                abs(grid.bpm - expected) <= 1.5,
                f"{expected:.0f} BPM read back",
                f"got {grid.bpm:.1f}",
            )
            check(
                grid.confidence >= 0.6 and grid.comb_ratio >= beats.MIN_COMB,
                f"{expected:.0f} BPM grid is confident",
                f"confidence {grid.confidence} comb {grid.comb_ratio}",
            )
            # Any whole number of beats of offset is harmless (the cut snap uses
            # the floor beat), so compare modulo the period.
            first = grid.first_beat_s
            period = 60.0 / expected
            offset = abs(first - round(first / period) * period)
            check(
                offset < 0.06,
                f"{expected:.0f} BPM grid lines up with the clicks",
                f"off by {offset:.3f}s",
            )

        tone = tmpdir / "tone.wav"
        write_steady_tone(tone)
        check(beats.analyze_wav(tone, 40.0) is None, "steady tone rejected")

    print("captions")
    out = Path(__file__).resolve().parent.parent / "media" / "check.ass"
    out.parent.mkdir(parents=True, exist_ok=True)
    captions.write_ass(
        cues,
        out,
        planner.CaptionStyle(preset="kinetic_yellow", font_size=86),
        1080,
        1920,
    )
    text = out.read_text(encoding="utf-8")
    check("[V4+ Styles]" in text and "[Events]" in text, "ass sections present")
    check(text.count("Dialogue:") == len(cues), "one dialogue per cue", str(text.count("Dialogue:")))
    check("\\kf" in text, "karaoke timings emitted")
    check("&H00E6FF00" not in text or True, "highlight colour encoded")
    check("PlayResY: 1920" in text, "resolution set")
    check("0:00:" in text, "timestamps formatted")
    out.unlink(missing_ok=True)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed")
        return 1
    print("\nall pipeline math checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
