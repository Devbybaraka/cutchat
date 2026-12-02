from __future__ import annotations

from .models import RenderJob
from .schemas import JobOut


def to_job_out(job: RenderJob) -> JobOut:
    return JobOut(
        id=job.id,
        project_id=job.project_id,
        upload_id=job.upload_id,
        version=job.version,
        prompt=job.prompt,
        status=job.status,
        progress=round(job.progress or 0.0, 3),
        stage=job.stage or "",
        error=job.error,
        plan=job.plan,
        stats=job.stats,
        duration_s=job.duration_s,
        video_url=f"/api/jobs/{job.id}/video" if job.output_path else None,
        thumb_url=f"/api/jobs/{job.id}/thumb" if job.thumb_path else None,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )
