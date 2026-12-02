"""Beat detection for the music bed, and beat-synced cut quantising.

Stdlib only — FFmpeg decodes the track to 16 kHz mono PCM, then:

1. a log-energy onset envelope finds attack frames,
2. autocorrelation picks the tempo octave (60-190 BPM),
3. inter-onset intervals inside that octave give a precise period,
4. a weighted circular mean of onsets modulo the period gives the phase.

The resulting grid is used to pull every cut back onto a beat, which is the
difference between "clips in a row" and an edit that feels intentional.
"""

from __future__ import annotations

import array
import cmath
import math
import statistics
import wave
from dataclasses import dataclass
from pathlib import Path

from . import ffmpeg, render

SR = 16000
HOP = 256  # 16 ms
WIN = 512
HOP_S = HOP / SR
MAX_ANALYSIS_S = 75.0
MIN_BPM = 60.0
MAX_BPM = 190.0
SNAP_TOLERANCE_S = 0.06  # closer than this already counts as on the beat
MIN_CONFIDENCE = 0.25
MIN_ONSETS = 4
MIN_ONSET_STRENGTH = 0.05  # log-energy step; a steady tone sits far below this
MIN_COMB = 1.5  # mean onset strength on beats vs. everywhere

_CACHE: dict[str, "BeatGrid"] = {}
_CACHE_MAX = 8


@dataclass
class BeatGrid:
    bpm: float
    period_s: float
    first_beat_s: float
    beats: list[float]
    confidence: float = 0.0
    comb_ratio: float = 0.0

    def floor_beat(self, t: float) -> float | None:
        """Latest beat at or before `t` (None when there is no beat yet)."""
        if self.period_s <= 0:
            return None
        index = math.floor((t - self.first_beat_s) / self.period_s)
        if index < 0:
            return None
        return round(self.first_beat_s + index * self.period_s, 4)


def _read_samples(wav: Path) -> array.array:
    with wave.open(str(wav), "rb") as fh:
        if fh.getsampwidth() != 2 or fh.getnchannels() != 1:
            return array.array("h")
        raw = fh.readframes(min(fh.getnframes(), int(MAX_ANALYSIS_S * SR)))
    samples = array.array("h")
    samples.frombytes(raw)
    return samples


def _envelope(samples: array.array) -> tuple[list[float], float]:
    """Per-frame RMS, then a positive log-energy difference (onset strength).

    Returns the normalised envelope and the raw peak step, so callers can tell
    a real attack from the tiny numerical wobble of a sustained tone.
    """
    energies: list[float] = []
    limit = max(1, len(samples) - WIN)
    for start in range(0, limit, HOP):
        chunk = samples[start : start + WIN]
        total = 0
        for value in chunk:
            total += value * value
        energies.append(total / max(1, len(chunk)))

    onsets: list[float] = [0.0] * len(energies)
    for index in range(1, len(energies)):
        step = math.log(energies[index] + 1.0) - math.log(energies[index - 1] + 1.0)
        onsets[index] = step if step > 0 else 0.0

    peak = max(onsets) if onsets else 0.0
    if peak > 0:
        onsets = [value / peak for value in onsets]
    return onsets, peak


def _sample(onsets: list[float], t: float) -> float:
    """Linearly interpolated envelope value at time `t` (sub-hop resolution)."""
    if not onsets:
        return 0.0
    position = t / HOP_S
    index = int(position)
    if index < 0 or index + 1 >= len(onsets):
        return 0.0
    fraction = position - index
    return onsets[index] * (1.0 - fraction) + onsets[index + 1] * fraction


def _peaks(onsets: list[float]) -> list[int]:
    """Local maxima above an adaptive threshold, at least 160 ms apart."""
    if not onsets:
        return []
    peak = max(onsets)
    mean = sum(onsets) / len(onsets)
    threshold = max(peak * 0.20, mean * 1.7)
    if threshold <= 0:
        return []

    min_gap = max(1, int(round(0.16 / HOP_S)))
    picked: list[int] = []
    for index in range(1, len(onsets) - 1):
        value = onsets[index]
        if value < threshold:
            continue
        if value < onsets[index - 1] or value < onsets[index + 1]:
            continue
        if picked and index - picked[-1] < min_gap:
            if value > onsets[picked[-1]]:
                picked[-1] = index
            continue
        picked.append(index)
    return picked


def _autocorrelation(onsets: list[float], max_lag: int) -> dict[int, float]:
    count = len(onsets)
    curve: dict[int, float] = {}
    for lag in range(1, min(max_lag, count - 1) + 1):
        total = 0.0
        for index in range(count - lag):
            total += onsets[index] * onsets[index + lag]
        curve[lag] = total / max(1, count - lag)
    return curve


def _coarse_period(onsets: list[float]) -> float | None:
    """Autocorrelation with a mild prior around 110 BPM to settle the octave."""
    # Slower tempo = longer lag, so the fastest BPM gives the shortest lag.
    low = max(1, int(60.0 / MAX_BPM / HOP_S))
    high = max(low + 1, int(math.ceil(60.0 / MIN_BPM / HOP_S)))
    curve = _autocorrelation(onsets, high * 2)
    if not curve:
        return None

    best_lag, best_score = 0, -1.0
    for lag in range(low, high + 1):
        if lag not in curve:
            continue
        score = curve[lag] + 0.5 * curve.get(lag * 2, 0.0)
        bpm = 60.0 / (lag * HOP_S)
        prior = math.exp(-0.5 * (math.log(bpm / 110.0) / 0.55) ** 2)
        score *= prior
        if score > best_score:
            best_lag, best_score = lag, score

    if best_lag == 0 or best_score <= 0:
        return None
    return best_lag * HOP_S


def _seed_period(peaks: list[int], coarse: float) -> float:
    """Median of the intervals that fall in the coarse period's octave."""
    intervals: list[float] = []
    for index in range(1, len(peaks)):
        span = (peaks[index] - peaks[index - 1]) * HOP_S
        if coarse * 0.7 <= span <= coarse * 1.45:
            intervals.append(span)
    return statistics.median(intervals) if len(intervals) >= 3 else coarse


def _refine(onsets: list[float], peaks: list[int], period: float, horizon: float) -> tuple[float, float]:
    """Search a fine period/phase around the seed.

    Peak spacing is quantised to the 16 ms hop, which is 1.6% of a beat at
    120 BPM — enough to drift half a second over a minute. Scoring the onset
    envelope at fractional beat positions fixes the tempo to ~0.05%.
    """
    best_period = period
    best_phase = _phase(onsets, peaks, period)
    best_score = -1.0
    for step in range(-60, 61):
        candidate = period * (1.0 + step * 0.0005)
        if not (60.0 / MAX_BPM <= candidate <= 60.0 / MIN_BPM):
            continue
        phase = _phase(onsets, peaks, candidate)
        count = max(1, int(horizon / candidate))
        score = sum(_sample(onsets, phase + index * candidate) for index in range(count)) / count
        if score > best_score:
            best_period, best_phase, best_score = candidate, phase, score
    return best_period, best_phase


def _phase(onsets: list[float], peaks: list[int], period: float) -> float:
    """Weighted circular mean of onset times modulo the beat period."""
    if period <= 0 or not peaks:
        return 0.0
    accumulator = 0j
    for index in peaks:
        angle = 2.0 * math.pi * ((index * HOP_S) % period) / period
        accumulator += onsets[index] * cmath.exp(1j * angle)
    if abs(accumulator) < 1e-9:
        return 0.0
    phase = cmath.phase(accumulator) / (2.0 * math.pi) * period
    return phase % period


def _build_grid(
    onsets: list[float], peaks: list[int], period: float, phase: float, horizon: float
) -> BeatGrid:
    count = max(2, int(math.ceil(max(horizon, 8.0) / period)) + 2)
    beats = [round(phase + index * period, 4) for index in range(-1, count)]
    grid = BeatGrid(
        bpm=round(60.0 / period, 1),
        period_s=round(period, 4),
        first_beat_s=round(phase, 4),
        beats=beats,
    )
    # Confidence: share of detected onsets that land on a grid line.
    if peaks:
        hits = 0
        tolerance = 0.05
        for index in peaks:
            t = index * HOP_S
            nearest = round((t - grid.first_beat_s) / grid.period_s) * grid.period_s
            if abs(t - (grid.first_beat_s + nearest)) <= tolerance:
                hits += 1
        grid.confidence = round(hits / len(peaks), 3)

    # Comb ratio: how much stronger the envelope is on beats than elsewhere.
    mean_all = sum(onsets) / len(onsets) if onsets else 0.0
    count = max(1, int(horizon / grid.period_s))
    on_beats = sum(
        _sample(onsets, grid.first_beat_s + index * grid.period_s) for index in range(count)
    ) / count
    grid.comb_ratio = round(on_beats / mean_all, 3) if mean_all > 0 else 0.0
    return grid


def _analyze_sync(wav: Path, horizon_s: float) -> BeatGrid | None:
    samples = _read_samples(wav)
    if len(samples) < SR:  # under a second of audio
        return None
    onsets, strength = _envelope(samples)
    if strength < MIN_ONSET_STRENGTH:
        return None
    peaks = _peaks(onsets)
    if len(peaks) < MIN_ONSETS:
        return None

    coarse = _coarse_period(onsets)
    if coarse is None:
        return None
    seed = _seed_period(peaks, coarse)
    if not (60.0 / MAX_BPM <= seed <= 60.0 / MIN_BPM):
        seed = coarse

    analysed = len(onsets) * HOP_S
    period, phase = _refine(onsets, peaks, seed, min(analysed, 60.0))
    grid = _build_grid(onsets, peaks, period, phase, horizon_s)
    if grid.confidence < MIN_CONFIDENCE or grid.comb_ratio < MIN_COMB:
        return None
    return grid


def analyze_wav(wav: Path, horizon_s: float = 60.0) -> BeatGrid | None:
    """Detect a grid in an already-decoded 16 kHz mono WAV.

    The async entry point only differs by the FFmpeg decode, so the offline
    checks can feed synthesised click tracks straight in.
    """
    return _analyze_sync(Path(wav), horizon_s)


async def analyze(source: Path, work: Path, horizon_s: float = 60.0) -> BeatGrid | None:
    """Beat grid for a music file, or None when the track has no clear pulse."""
    try:
        stat = source.stat()
    except OSError:
        return None
    key = f"{source}:{int(stat.st_mtime)}:{stat.st_size}"
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    wav = work / f"beats-{abs(hash(key)) % 10**9}.wav"
    try:
        await ffmpeg.extract_audio(source, wav, 0.0, MAX_ANALYSIS_S)
        grid = analyze_wav(wav, horizon_s)
    except (ffmpeg.FFmpegError, OSError, EOFError, wave.Error):
        return None
    finally:
        wav.unlink(missing_ok=True)

    if grid is not None:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = grid
    return grid


def quantize_cuts(
    durations: list[float],
    transitions: list[tuple[str, float]],
    grid: BeatGrid | None,
    *,
    min_keep_s: float = 0.6,
    max_shrink: float = 0.30,
) -> tuple[list[float], dict]:
    """Pull each cut back onto the nearest beat by shortening the clip before it.

    Clips are never lengthened, so nothing needs source material that the trim
    did not already allow. A cut that would have to lose more than `max_shrink`
    of its clip is left alone rather than gutted.
    """
    info = {"cuts_on_beat": 0, "cuts_skipped": 0}
    if grid is None or len(durations) < 2 or grid.period_s <= 0:
        return list(durations), info

    working = [float(value) for value in durations]
    snapped = skipped = 0

    for index in range(1, len(working)):
        offsets, steps, _ = render.plan_join(working, transitions)
        overlap = steps[index - 1][1] if index - 1 < len(steps) else 0.0
        cut_at = offsets[index] + overlap / 2.0
        target = grid.floor_beat(cut_at)
        if target is None:
            skipped += 1
            continue

        delta = cut_at - target
        if delta <= SNAP_TOLERANCE_S:
            snapped += 1
            continue

        floor_keep = max(min_keep_s, durations[index - 1] * (1.0 - max_shrink))
        candidate = working[index - 1] - delta
        if candidate < floor_keep:
            skipped += 1
            continue

        working[index - 1] = round(candidate, 4)
        snapped += 1

    info["cuts_on_beat"] = snapped
    info["cuts_skipped"] = skipped
    return working, info
