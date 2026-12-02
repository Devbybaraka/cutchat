"""Standalone background worker.

Run alongside the API:  python -m app.worker

Each job runs in its own thread (Whisper + FFmpeg are blocking) while the
event loop keeps polling the queue. Safe to run several workers: job claiming
uses `FOR UPDATE SKIP LOCKED` on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from .config import settings
from .db import SessionLocal, init_db, is_postgres
from .models import JobStatus, RenderJob
from .services.pipeline import _run_guarded

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s [worker] %(message)s",
)
log = logging.getLogger(__name__)

MAX_CONCURRENT = 2


async def claim_job() -> str | None:
    """Atomically move one queued job to `probing` and return its id."""
    async with SessionLocal() as session:
        stmt = (
            select(RenderJob)
            .where(RenderJob.status == JobStatus.queued.value)
            .order_by(RenderJob.created_at.asc())
            .limit(1)
        )
        if is_postgres():
            stmt = stmt.with_for_update(skip_locked=True)

        async with session.begin():
            job = (await session.execute(stmt)).scalar_one_or_none()
            if job is None:
                return None
            job.status = JobStatus.probing.value
            job.stage = "Starting"
            job.progress = 0.02
            job.started_at = datetime.now(timezone.utc)
            session.add(job)
        return job.id


async def requeue_orphans(max_age_s: int = 900) -> None:
    """Jobs stuck in a working state after a crash go back in the queue.

    Only jobs that stopped reporting for a while are touched, so a second
    worker starting up does not steal work that is actively being rendered.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_s)
    async with SessionLocal() as session:
        working = [s.value for s in JobStatus if s.value in ("probing", "transcribing", "planning", "rendering")]
        await session.execute(
            update(RenderJob)
            .where(RenderJob.status.in_(working), RenderJob.started_at < cutoff)
            .values(status=JobStatus.queued.value, stage="Requeued after restart")
        )
        await session.commit()


def _task_done(task: asyncio.Task) -> None:
    """Forget the task and surface anything `_run_guarded` could not catch."""
    running_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.error("Job task crashed: %s", exc)


# Tasks live at module scope so `_task_done` (a plain callback) can drop them.
running_tasks: set[asyncio.Task] = set()


async def main() -> None:
    await init_db()
    await requeue_orphans()
    log.info("Worker started (poll=%ss, concurrency=%d)", settings.worker_poll_interval_s, MAX_CONCURRENT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows
            signal.signal(sig, lambda *_: stop.set())

    running = running_tasks
    try:
        while not stop.is_set():
            if len(running) >= MAX_CONCURRENT:
                await asyncio.sleep(0.5)
                continue
            job_id = await claim_job()
            if job_id is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_s)
                except asyncio.TimeoutError:
                    pass
                continue

            log.info("Claimed job %s", job_id)
            # `_run_guarded` is a coroutine function: it must be scheduled on the
            # loop. Passing it to `asyncio.to_thread` called it synchronously and
            # threw the resulting coroutine away, leaving jobs stuck at
            # `probing`. The pipeline awaits its own blocking work (FFmpeg
            # subprocesses, Whisper via `asyncio.to_thread`), so the task is safe
            # on the main loop and several renders still overlap.
            task = asyncio.create_task(_run_guarded(job_id))
            running.add(task)
            task.add_done_callback(_task_done)
    finally:
        if running:
            log.info("Waiting for %d in-flight job(s)…", len(running))
            await asyncio.gather(*running, return_exceptions=True)
        log.info("Worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
