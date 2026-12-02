"""End-to-end render check against a real FFmpeg binary.

    FFMPEG_BIN=/path/to/ffmpeg FFPROBE_BIN=/path/to/ffprobe \
    DATABASE_URL=sqlite+aiosqlite:///../verify.db MEDIA_ROOT=../verify-media \
    python scripts/verify_render.py

Builds a synthetic landscape clip with a silent gap, then runs the real
`pipeline.process_job` twice:

1. without a transcript (silence-only editing, no captions)
2. with an injected fake transcript (captions ON, kinetic yellow ASS burn-in)

Exit code is non-zero if either render fails or the output is wrong.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.models import Project, RenderJob, Upload  # noqa: E402
from app.services import captions, ffmpeg, pipeline, planner, transcribe  # noqa: E402

DURATION = 18.0
CLIP = settings.media_path / "verify-source.mp4"


def make_clip() -> None:
    """640x360 landscape, tone with a 3 s dropout at 6–9 s, plus a 2 s tail gap."""
    subprocess.run(
        [
            settings.ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={DURATION}",
            "-f", "lavfi", "-i", f"sine=frequency=330:duration={DURATION}",
            "-af", "volume=enable='between(t,6,9)+between(t,16,18)':volume=0",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(CLIP),
        ],
        check=True,
        capture_output=True,
    )
    print(f"source clip: {CLIP}")


async def make_job(project_id: str, upload_id: str, prompt: str, version: int) -> str:
    async with SessionLocal() as session:
        job = RenderJob(
            project_id=project_id,
            upload_id=upload_id,
            version=version,
            prompt=prompt,
            status="queued",
            stage="Queued",
        )
        session.add(job)
        await session.commit()
        return job.id


async def read_job(job_id: str) -> RenderJob:
    async with SessionLocal() as session:
        job = await session.get(RenderJob, job_id)
        assert job is not None
        return job


async def setup() -> tuple[str, str]:
    await init_db()
    async with SessionLocal() as session:
        project = Project(title="verify")  # type: ignore[call-arg]
        session.add(project)
        await session.flush()
        upload = Upload(
            project_id=project.id,
            filename="verify-source.mp4",
            size_bytes=CLIP.stat().st_size,
            chunk_size=1024,
            total_chunks=1,
            received_chunks=[0],
            status="ready",
            source_path=str(CLIP),
        )
        session.add(upload)
        await session.commit()
        return project.id, upload.id


FAKE_WORDS = [
    (f"word{i}", i * 0.55, i * 0.55 + 0.45) for i in range(32)
]


def install_fake_transcript() -> None:
    async def fake_transcribe(wav):  # noqa: ANN001, ANN202
        return {
            "engine": "fake",
            "language": "en",
            "words": [
                {"w": text, "start": start, "end": end} for text, start, end in FAKE_WORDS
            ],
            "segments": [],
        }

    transcribe.transcribe = fake_transcribe  # type: ignore[assignment]


async def main() -> int:
    problems: list[str] = []
    if not CLIP.exists():
        make_clip()

    project_id, upload_id = await setup()

    print("\n[1/2] silence-only render")
    job_id = await make_job(project_id, upload_id, "make it a 9:16 vertical short", 1)
    await pipeline.process_job(job_id)
    job = await read_job(job_id)

    print(f"  status={job.status} stage={job.stage} error={(job.error or '')[:200]}")
    if job.status != "done":
        problems.append(f"render failed: {job.error}")
    else:
        out = Path(job.output_path or "")
        print(f"  output={out} exists={out.exists()} size={out.stat().st_size if out.exists() else 0}")
        if not out.exists() or out.stat().st_size < 20_000:
            problems.append("output file missing or suspiciously small")
        else:
            info = await ffmpeg.probe(out)
            print(f"  probe: {info.width}x{info.height} {info.duration_s}s audio={info.has_audio}")
            if (info.width, info.height) != (1080, 1920):
                problems.append(f"expected 1080x1920, got {info.width}x{info.height}")
            if not info.has_audio:
                problems.append("output lost its audio track")
            removed = float((job.stats or {}).get("source_duration_s", 0)) - float(
                (job.stats or {}).get("output_duration_s", 0)
            )
            print(f"  removed {removed:.2f}s via {(job.stats or {}).get('silence_cuts')} silence cuts")
            if removed < 3:
                problems.append(f"expected the 3 s dropout to be cut, removed {removed:.2f}s")
            if not job.thumb_path or not Path(job.thumb_path).exists():
                problems.append("thumbnail missing")

    print("\n[2/2] captions render (fake word timestamps)")
    install_fake_transcript()
    job2_id = await make_job(
        project_id, upload_id, "add dynamic yellow captions, make it 9:16", 2
    )
    await pipeline.process_job(job2_id)
    job2 = await read_job(job2_id)
    print(f"  status={job2.status} stage={job2.stage} error={(job2.error or '')[:300]}")
    if job2.status != "done":
        problems.append(f"caption render failed: {job2.error}")
    else:
        stats = job2.stats or {}
        print(f"  captions={stats.get('captions')} engine={stats.get('transcript_engine')}")
        print(f"  plan={planner.EditPlan.model_validate(job2.plan).captions.preset if job2.plan else None}")
        if not stats.get("captions"):
            problems.append("no caption cues were produced")
        out2 = Path(job2.output_path or "")
        if not out2.exists():
            problems.append("caption render produced no file")
        else:
            info2 = await ffmpeg.probe(out2)
            print(f"  probe: {info2.width}x{info2.height} {info2.duration_s}s")
            if (info2.width, info2.height) != (1080, 1920):
                problems.append(f"caption render wrong size {info2.width}x{info2.height}")

    if problems:
        print("\nFAILED:")
        for problem in problems:
            print(f" - {problem}")
        return 1
    print("\nrender verification passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
