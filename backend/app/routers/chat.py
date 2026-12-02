from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..db import get_session
from ..models import JobStatus, Message, Project, RenderJob, Upload
from ..schemas import (
    ChatRequest,
    ChatResponse,
    EditSettings,
    JobOut,
    MessageOut,
    ProjectCreate,
    ProjectOut,
    UploadAssetOut,
)
from ..serializers import to_job_out
from ..services import ffmpeg, planner
from ..services.planner import ClipSpec, EditPlan

router = APIRouter(prefix="/api", tags=["projects"])

MAX_TIMELINE_CLIPS = 12


async def _load_project(session: AsyncSession, project_id: str) -> Project:
    project = (
        await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .options(selectinload(Project.messages), selectinload(Project.jobs))
        )
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _project_out(project: Project) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        title=project.title,
        created_at=project.created_at,
        messages=[MessageOut.model_validate(m) for m in project.messages],
        jobs=[to_job_out(j) for j in project.jobs],
    )


def _seed_plan(
    uploads: list[Upload],
    settings_payload: EditSettings | None,
    base: EditPlan | None,
) -> EditPlan:
    """Turn the timeline UI state into the starting edit plan.

    The worker still parses the prompt on top of this, so a sentence like
    "make it black and white" can override the toolbar.
    """
    plan = (base or EditPlan()).model_copy(deep=True)
    overrides = (
        {c.upload_id: c for c in (settings_payload.clips or [])}
        if settings_payload
        else {}
    )

    clips: list[ClipSpec] = []
    for upload in uploads:
        override = overrides.get(upload.id)
        clips.append(
            ClipSpec(
                upload_id=upload.id,
                label=upload.filename,
                trim_start_s=override.trim_start_s if override else 0.0,
                trim_end_s=override.trim_end_s if override else None,
                speed=override.speed if override else 1.0,
                look=override.look if override else None,
                transition_in=override.transition_in if override else None,
                transition_s=override.transition_s if override else None,
                mute=override.mute if override else False,
                volume_db=override.volume_db if override else 0.0,
                role=(override.role if override and override.role else "auto"),  # type: ignore[arg-type]
            )
        )
    plan.clips = clips

    if settings_payload is None:
        return plan

    s = settings_payload
    if s.aspect:
        plan.aspect = s.aspect
    if s.look:
        plan.look = s.look
    if s.beat_sync is not None:
        plan.beat_sync = s.beat_sync
    if s.transition:
        plan.transition = s.transition
    if s.transition_s is not None:
        plan.transition_s = s.transition_s
    if s.speed is not None:
        plan.speed = s.speed
    if s.punch_zoom is not None:
        plan.punch_zoom = s.punch_zoom
    if s.remove_silence is not None:
        plan.remove_silence = s.remove_silence
    if s.remove_fillers is not None:
        plan.remove_fillers = s.remove_fillers
    if s.hook_title is not None:
        plan.hook_title = s.hook_title.strip() or None
    if s.overlays is not None:
        plan.overlays = s.overlays
    if s.captions_enabled is not None:
        plan.captions.enabled = s.captions_enabled
    if s.captions_preset:
        plan.captions.preset = s.captions_preset
    if s.captions_position:
        plan.captions.position = s.captions_position
    if s.music_enabled is not None:
        plan.music.enabled = s.music_enabled
    if s.music_track:
        plan.music.track = s.music_track
    return plan


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(
    payload: ProjectCreate, session: AsyncSession = Depends(get_session)
) -> ProjectOut:
    project = Project(title=(payload.title or "Untitled project")[:200])
    session.add(project)
    await session.commit()
    return await _get_project(project.id, session)


@router.get("/projects", response_model=list[ProjectOut])
async def list_projects(session: AsyncSession = Depends(get_session)) -> list[ProjectOut]:
    projects = (
        await session.execute(
            select(Project)
            .options(selectinload(Project.messages), selectinload(Project.jobs))
            .order_by(Project.created_at.desc())
            .limit(50)
        )
    ).scalars().all()
    return [_project_out(p) for p in projects]


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def _get_project(project_id: str, session: AsyncSession = Depends(get_session)) -> ProjectOut:
    project = await _load_project(session, project_id)
    return _project_out(project)


@router.get("/projects/{project_id}/uploads", response_model=list[UploadAssetOut])
async def list_project_uploads(
    project_id: str, session: AsyncSession = Depends(get_session)
) -> list[UploadAssetOut]:
    """Every ready file in the project's media bin, with duration and kind."""
    if await session.get(Project, project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")

    uploads = (
        await session.execute(
            select(Upload)
            .where(Upload.project_id == project_id, Upload.status == "ready")
            .order_by(Upload.created_at.asc())
        )
    ).scalars().all()

    assets: list[UploadAssetOut] = []
    for upload in uploads:
        if not upload.source_path or not Path(upload.source_path).exists():
            continue
        try:
            info = await ffmpeg.probe(Path(upload.source_path))
        except ffmpeg.FFmpegError:
            continue
        assets.append(
            UploadAssetOut(
                id=upload.id,
                filename=upload.filename,
                size_bytes=upload.size_bytes,
                duration_s=info.duration_s,
                width=info.width,
                height=info.height,
                kind="video" if info.has_video else "audio",
                has_audio=info.has_audio,
                created_at=upload.created_at,
            )
        )
    return assets


def _timeline_upload_ids(payload: ChatRequest, base_job: RenderJob | None) -> list[str]:
    ids = list(payload.upload_ids or [])
    if payload.upload_id and payload.upload_id not in ids:
        ids.insert(0, payload.upload_id)
    if ids:
        return ids
    if base_job is not None and base_job.plan:
        try:
            plan = EditPlan.model_validate(base_job.plan)
        except Exception:  # noqa: BLE001 - fall back to upload_id below
            plan = None
        if plan is not None and plan.clips:
            return [c.upload_id for c in plan.clips]
    return []


@router.post("/projects/{project_id}/chat", response_model=ChatResponse)
async def chat(
    project_id: str, payload: ChatRequest, session: AsyncSession = Depends(get_session)
) -> ChatResponse:
    """One chat turn. Creates a render job for the media on the timeline."""
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    user_msg = Message(project_id=project_id, role="user", content=payload.message.strip())
    session.add(user_msg)
    await session.flush()

    base_job: RenderJob | None = None
    if payload.job_id:
        base_job = await session.get(RenderJob, payload.job_id)
        if base_job is None or base_job.project_id != project_id:
            raise HTTPException(status_code=404, detail="Job not found in this project")

    upload_ids = _timeline_upload_ids(payload, base_job)
    if not upload_ids:
        upload_ids = list(
            (
                await session.execute(
                    select(Upload.id)
                    .where(Upload.project_id == project_id, Upload.status == "ready")
                    .order_by(Upload.created_at.asc())
                    .limit(MAX_TIMELINE_CLIPS)
                )
            ).scalars()
        )

    uploads: list[Upload] = []
    for upload_id in upload_ids[:MAX_TIMELINE_CLIPS]:
        upload = await session.get(Upload, upload_id)
        if upload is not None and upload.status == "ready" and upload.source_path:
            uploads.append(upload)

    if not uploads:
        assistant = Message(
            project_id=project_id,
            role="assistant",
            content=(
                "Drop a video clip or an audio file on the timeline first — MP4/MOV and "
                "MP3/WAV/M4A all work. Then tell me what to change."
            ),
        )
        session.add(assistant)
        await session.commit()
        await session.refresh(user_msg)
        await session.refresh(assistant)
        return ChatResponse(
            message=MessageOut.model_validate(user_msg),
            assistant=MessageOut.model_validate(assistant),
        )

    base_plan: EditPlan | None = None
    if base_job is not None and base_job.plan:
        try:
            base_plan = EditPlan.model_validate(base_job.plan)
        except Exception:  # noqa: BLE001
            base_plan = None

    seed = _seed_plan(uploads, payload.settings, base_plan)

    version = 1 if base_job is None else base_job.version + 1
    job = RenderJob(
        project_id=project_id,
        upload_id=uploads[0].id,
        version=version,
        prompt=payload.message.strip(),
        status=JobStatus.queued.value,
        stage="Queued",
        progress=0.0,
        plan=seed.model_dump(),
    )
    session.add(job)
    await session.flush()

    bits = [f"{len(uploads)} source{'s' if len(uploads) > 1 else ''}"]
    if seed.look and seed.look != "none":
        bits.append(f"{seed.look} look")
    if seed.transition and seed.transition != "cut":
        bits.append(f"{seed.transition} transitions")
    if any(clip.speed and clip.speed != 1.0 for clip in seed.clips) or seed.speed != 1.0:
        bits.append("speed ramp")
    label = f"v{version}"
    assistant = Message(
        project_id=project_id,
        role="assistant",
        content=(
            f"On it — rendering {label} from {', '.join(bits)} at {seed.aspect}. "
            "Listening, cutting dead air, framing and burning the edit; progress is on the card."
        ),
        job_id=job.id,
    )
    session.add(assistant)
    await session.commit()
    await session.refresh(user_msg)
    await session.refresh(assistant)
    await session.refresh(job)

    return ChatResponse(
        message=MessageOut.model_validate(user_msg),
        assistant=MessageOut.model_validate(assistant),
        job=to_job_out(job),
    )


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: str, session: AsyncSession = Depends(get_session)) -> JobOut:
    job = await session.get(RenderJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return to_job_out(job)


@router.post("/jobs/{job_id}/retry", response_model=JobOut)
async def retry_job(job_id: str, session: AsyncSession = Depends(get_session)) -> JobOut:
    job = await session.get(RenderJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status not in (JobStatus.failed.value, JobStatus.canceled.value):
        raise HTTPException(status_code=409, detail="Only failed jobs can be retried")
    job.status = JobStatus.queued.value
    job.stage = "Queued"
    job.progress = 0.0
    job.error = None
    await session.commit()
    return to_job_out(job)


@router.get("/jobs/{job_id}/video")
async def get_video(job_id: str, session: AsyncSession = Depends(get_session)) -> FileResponse:
    job = await session.get(RenderJob, job_id)
    if job is None or not job.output_path or not Path(job.output_path).exists():
        raise HTTPException(status_code=404, detail="Rendered video not available")
    return FileResponse(
        job.output_path,
        media_type="video/mp4",
        filename=f"cutchat-{job.project_id[:8]}-v{job.version}.mp4",
    )


@router.get("/jobs/{job_id}/thumb")
async def get_thumb(job_id: str, session: AsyncSession = Depends(get_session)) -> FileResponse:
    job = await session.get(RenderJob, job_id)
    if job is None or not job.thumb_path or not Path(job.thumb_path).exists():
        raise HTTPException(status_code=404, detail="Thumbnail not available")
    return FileResponse(job.thumb_path, media_type="image/jpeg")


@router.get("/capabilities")
async def capabilities() -> dict:
    """What the editor UI can offer (looks, transitions, music, caption presets)."""
    from ..services.render import LOOKS, XFADE

    return {
        "looks": list(LOOKS),
        "transitions": list(XFADE),
        "music_tracks": sorted(planner.available_music()),
    }
