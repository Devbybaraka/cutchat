from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .services.planner import TextOverlay


class ProjectCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class MessageOut(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    job_id: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class JobOut(BaseModel):
    id: str
    project_id: str
    upload_id: str
    version: int
    prompt: str
    status: str
    progress: float
    stage: str
    error: str | None = None
    plan: dict | None = None
    stats: dict | None = None
    duration_s: float | None = None
    video_url: str | None = None
    thumb_url: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class ProjectOut(BaseModel):
    id: str
    title: str
    created_at: datetime
    messages: list[MessageOut] = []
    jobs: list[JobOut] = []


class UploadInit(BaseModel):
    filename: str = Field(min_length=1, max_length=400)
    size_bytes: int = Field(gt=0)
    content_type: str | None = None
    project_id: str | None = None
    chunk_size: int | None = None


class UploadOut(BaseModel):
    id: str
    project_id: str | None
    filename: str
    size_bytes: int
    chunk_size: int
    total_chunks: int
    received_chunks: list[int]
    missing_chunks: list[int]
    status: str
    source_ready: bool
    error: str | None = None

    model_config = {"from_attributes": True}


class UploadCompleteOut(BaseModel):
    upload: UploadOut
    duration_s: float | None = None
    width: int | None = None
    height: int | None = None


class UploadAssetOut(BaseModel):
    """A ready upload, probed so the timeline can show it."""

    id: str
    filename: str
    size_bytes: int
    duration_s: float
    width: int
    height: int
    kind: Literal["video", "audio"]
    has_audio: bool
    created_at: datetime


class ClipOverride(BaseModel):
    """Timeline settings for one clip, sent by the editor UI."""

    upload_id: str
    trim_start_s: float = Field(default=0.0, ge=0)
    trim_end_s: float | None = Field(default=None, ge=0)
    speed: float = Field(default=1.0, ge=0.25, le=4.0)
    look: str | None = None
    transition_in: str | None = None
    transition_s: float | None = None
    mute: bool = False
    volume_db: float = 0.0
    role: Literal["auto", "main", "broll", "audiogram", "voice", "music"] | None = None


class EditSettings(BaseModel):
    """Structured controls from the CapCut-style toolbar."""

    aspect: Literal["9:16", "1:1", "16:9", "source"] | None = None
    look: str | None = None
    beat_sync: bool | None = None
    transition: str | None = None
    transition_s: float | None = Field(default=None, ge=0.1, le=1.5)
    speed: float | None = Field(default=None, ge=0.25, le=4.0)
    punch_zoom: bool | None = None
    remove_silence: bool | None = None
    remove_fillers: bool | None = None
    hook_title: str | None = Field(default=None, max_length=120)
    overlays: list[TextOverlay] | None = None
    captions_enabled: bool | None = None
    captions_preset: Literal["kinetic_yellow", "kinetic_white", "karaoke_pill", "minimal"] | None = None
    captions_position: Literal["bottom", "center", "top"] | None = None
    music_enabled: bool | None = None
    music_track: str | None = None
    clips: list[ClipOverride] | None = None


class ChatRequest(BaseModel):
    """A chat turn: prompt + the media on the timeline."""

    message: str = Field(min_length=1, max_length=4000)
    upload_id: str | None = None
    upload_ids: list[str] | None = None
    job_id: str | None = None  # when set, treat as a revision of this job
    settings: EditSettings | None = None


class ChatResponse(BaseModel):
    message: MessageOut
    assistant: MessageOut | None = None
    job: JobOut | None = None
