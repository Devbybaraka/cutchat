from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .planner import CaptionStyle, TextOverlay

Interval = tuple[float, float]


@dataclass
class Cue:
    start: float  # output-timeline seconds
    end: float
    words: list[tuple[str, float, float]]  # text, start, end (output timeline)


def merge_intervals(ranges: list[Interval], gap: float = 0.0) -> list[Interval]:
    if not ranges:
        return []
    ordered = sorted((max(0.0, s), max(0.0, e)) for s, e in ranges if e > s)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def subtract(keeps: list[Interval], cuts: list[Interval]) -> list[Interval]:
    out = list(keeps)
    for cut_s, cut_e in merge_intervals(cuts):
        next_out: list[Interval] = []
        for s, e in out:
            if cut_e <= s or cut_s >= e:
                next_out.append((s, e))
                continue
            if cut_s > s:
                next_out.append((s, round(cut_s, 3)))
            if cut_e < e:
                next_out.append((round(cut_e, 3), e))
        out = next_out
    return [(s, e) for s, e in out if e - s > 0.08]


def keep_intervals(
    duration: float,
    *,
    silences: list[Interval],
    filler_ranges: list[Interval],
    remove_silence: bool,
    remove_fillers: bool,
    pad_ms: int,
    target_duration_s: int | None,
) -> list[Interval]:
    keeps: list[Interval] = [(0.0, duration)]
    if remove_silence:
        keeps = subtract(keeps, silences)
    if remove_fillers:
        keeps = subtract(keeps, filler_ranges)
    keeps = merge_intervals(keeps, gap=0.08)

    pad = pad_ms / 1000
    padded = merge_intervals([(max(0.0, s - pad), min(duration, e + pad)) for s, e in keeps], gap=0.02)

    if target_duration_s:
        trimmed: list[Interval] = []
        total = 0.0
        for s, e in padded:
            if total >= target_duration_s:
                break
            room = target_duration_s - total
            if e - s <= room:
                trimmed.append((s, e))
                total += e - s
            else:
                trimmed.append((s, s + room))
                total += room
        padded = trimmed

    return padded if padded else [(0.0, min(duration, target_duration_s or duration))]


class Timeline:
    """Maps source time -> output time across the kept intervals."""

    def __init__(self, keeps: list[Interval]) -> None:
        self.keeps = keeps
        self.offsets: list[float] = []
        cursor = 0.0
        for s, e in keeps:
            self.offsets.append(cursor)
            cursor += e - s
        self.total = round(cursor, 3)

    def map_point(self, t: float) -> float | None:
        for (s, e), offset in zip(self.keeps, self.offsets):
            if s <= t <= e:
                return round(offset + (t - s), 3)
        return None

    def map_words(self, words: list[dict]) -> list[dict]:
        """Clip words to the kept timeline and remap them."""
        mapped: list[dict] = []
        for word in words:
            ws, we = float(word["start"]), float(word["end"])
            for (s, e), offset in zip(self.keeps, self.offsets):
                lo, hi = max(ws, s), min(we, e)
                if hi - lo < 0.03:
                    continue
                mapped.append(
                    {
                        "w": word["w"],
                        "start": round(offset + (lo - s), 3),
                        "end": round(offset + (hi - s), 3),
                    }
                )
        mapped.sort(key=lambda w: w["start"])
        return mapped


def group_into_cues(words: list[dict], max_words: int = 4, max_gap: float = 0.5) -> list[Cue]:
    cues: list[Cue] = []
    bucket: list[dict] = []

    def flush() -> None:
        if not bucket:
            return
        cues.append(
            Cue(
                start=bucket[0]["start"],
                end=bucket[-1]["end"],
                words=[(w["w"], w["start"], w["end"]) for w in bucket],
            )
        )
        bucket.clear()

    for word in words:
        if bucket:
            gap = word["start"] - bucket[-1]["end"]
            if gap > max_gap or len(bucket) >= max_words:
                flush()
        bucket.append(word)
    flush()
    return cues


def _ass_time(t: float) -> str:
    t = max(t, 0.0)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_color(hex_color: str) -> str:
    """#RRGGBB -> ASS &H00BBGGRR."""
    value = hex_color.lstrip("#")
    if len(value) != 6:
        value = "FFE600"
    r, g, b = value[0:2], value[2:4], value[4:6]
    return f"&H00{b}{g}{r}"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


PRESETS = {
    "kinetic_yellow": ("Arial", 86, "&H00000000", "&H000000FF"),
    "kinetic_white": ("Arial", 92, "&H00000000", "&H00FFFFFF"),
    "karaoke_pill": ("Arial", 76, "&H00000000", "&H00FFFFFF"),
    "minimal": ("Arial", 64, "&H00000000", "&H00FFFFFF"),
}

OVERLAY_POSITIONS = {
    "top": (8, 0.50, 0.10),
    "center": (5, 0.50, 0.46),
    "bottom": (2, 0.50, 0.84),
}


def write_ass(
    cues: list[Cue],
    path: Path,
    style: CaptionStyle,
    width: int,
    height: int,
    overlays: list[TextOverlay] | None = None,
) -> Path:
    """Word-synced ASS subtitles plus CapCut-style burned-in text overlays."""
    font, size, outline, primary = PRESETS.get(style.preset, PRESETS["kinetic_yellow"])
    size = style.font_size or size
    highlight = _ass_color(style.highlight_color)

    if style.preset in ("kinetic_yellow", "kinetic_white"):
        primary_colour = "&H00FFFFFF"  # spoken word -> white
        secondary_colour = highlight   # upcoming/active word -> highlight
    else:
        primary_colour = primary
        secondary_colour = highlight

    align = {"bottom": 2, "center": 5, "top": 8}[style.position]
    margin_v = int(height * 0.16) if style.position == "bottom" else int(height * 0.06)

    title_size = max(52, int(width * 0.088))
    subtitle_size = max(34, int(width * 0.049))
    tag_size = max(30, int(width * 0.041))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Base,{font},{size},{primary_colour},{secondary_colour},{outline},&H80000000,-1,0,0,0,100,100,0,0,1,5,2,{align},90,90,{margin_v},1
Style: Title,Arial,{title_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,5,70,70,40,1
Style: Subtitle,Arial,{subtitle_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,4,2,2,90,90,{int(height * 0.20)},1
Style: Tag,Arial,{tag_size},&H00101010,&H00101010,&H0000E6FF,&H0000E6FF,-1,0,0,0,100,100,0,0,3,10,0,1,70,70,{int(height * 0.08)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]

    for cue in cues:
        start = _ass_time(cue.start)
        end = _ass_time(max(cue.end, cue.start + 0.12))

        pieces: list[str] = []
        for text, ws, we in cue.words:
            token = _escape(text)
            if style.uppercase:
                token = token.upper()
            duration_cs = max(1, int(round((we - ws) * 100)))
            # \kf sweeps the highlight across the word while it is spoken.
            pieces.append(f"{{\\kf{duration_cs}}}{token}")

        body = " ".join(pieces)
        if style.preset == "karaoke_pill":
            body = "{\\an5}" + body
        intro = "{\\fad(70,70)}"
        lines.append(f"Dialogue: 0,{start},{end},Base,,0,0,0,,{intro}{body}")

    for overlay in overlays or []:
        text = overlay.text.strip()
        if not text:
            continue
        start = _ass_time(max(0.0, overlay.start_s))
        end = _ass_time(max(overlay.start_s + 0.2, overlay.end_s))
        style_name = {"title": "Title", "subtitle": "Subtitle", "tag": "Tag"}[overlay.style]
        an, x_rel, y_rel = OVERLAY_POSITIONS[overlay.position]
        if overlay.style == "tag":
            an, x_rel, y_rel = 1, 0.06, 0.90
        x = int(width * x_rel)
        y = int(height * y_rel)
        tags = f"\\an{an}\\pos({x},{y})\\fad(160,200)"
        color = (overlay.color or "#FFFFFF").strip()
        if color.upper() not in ("#FFFFFF", "WHITE"):
            tags += f"\\c{_ass_color(color)}"
        lines.append(
            f"Dialogue: 0,{start},{end},{style_name},,0,0,0,,{{{tags}}}{_escape(text)}"
        )

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
