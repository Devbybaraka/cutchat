from __future__ import annotations

import math
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_session
from ..models import Project, Upload, UploadPart
from ..schemas import UploadCompleteOut, UploadInit, UploadOut
from ..services import ffmpeg

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus"}
ALLOWED_EXT = VIDEO_EXT | AUDIO_EXT
CHUNK_ENDPOINT_SLACK = 512  # tolerate multipart/framing noise on size checks


def upload_dir(upload_id: str) -> Path:
    return settings.media_path / "uploads" / upload_id


def parts_dir(upload_id: str) -> Path:
    return upload_dir(upload_id) / "parts"


def _missing(upload: Upload) -> list[int]:
    received = set(upload.received_chunks or [])
    return [i for i in range(upload.total_chunks) if i not in received]


def _to_out(upload: Upload) -> UploadOut:
    return UploadOut(
        id=upload.id,
        project_id=upload.project_id,
        filename=upload.filename,
        size_bytes=upload.size_bytes,
        chunk_size=upload.chunk_size,
        total_chunks=upload.total_chunks,
        received_chunks=sorted(set(upload.received_chunks or [])),
        missing_chunks=_missing(upload),
        status=upload.status,
        source_ready=bool(upload.source_path) and upload.status == "ready",
        error=upload.error,
    )


@router.post("", response_model=UploadOut, status_code=201)
async def init_upload(
    payload: UploadInit, session: AsyncSession = Depends(get_session)
) -> UploadOut:
    """Create an upload session. The browser then PUTs each chunk by index."""
    ext = Path(payload.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(
            status_code=415,
            detail=(
                f"Unsupported file type '{ext}'. Allowed video: "
                f"{', '.join(sorted(VIDEO_EXT))}; audio: {', '.join(sorted(AUDIO_EXT))}"
            ),
        )
    if payload.size_bytes > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="File is larger than the configured limit")

    if payload.project_id:
        if await session.get(Project, payload.project_id) is None:
            raise HTTPException(status_code=404, detail="Project not found")

    chunk_size = payload.chunk_size or settings.chunk_size_bytes
    chunk_size = max(256 * 1024, min(chunk_size, settings.max_chunk_bytes))
    total_chunks = max(1, math.ceil(payload.size_bytes / chunk_size))

    upload = Upload(
        project_id=payload.project_id,
        filename=Path(payload.filename).name[:400],
        content_type=payload.content_type,
        size_bytes=payload.size_bytes,
        chunk_size=chunk_size,
        total_chunks=total_chunks,
        received_chunks=[],
        status="uploading",
    )
    session.add(upload)
    await session.commit()
    await session.refresh(upload)

    parts_dir(upload.id).mkdir(parents=True, exist_ok=True)
    return _to_out(upload)


@router.get("/{upload_id}", response_model=UploadOut)
async def get_upload(upload_id: str, session: AsyncSession = Depends(get_session)) -> UploadOut:
    upload = await session.get(Upload, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    return _to_out(upload)


@router.put("/{upload_id}/chunks/{index}")
async def put_chunk(
    upload_id: str,
    index: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Store one raw chunk. Retries are idempotent — same index just overwrites."""
    upload = await session.get(Upload, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    if upload.status != "uploading":
        raise HTTPException(status_code=409, detail=f"Upload is '{upload.status}', not accepting chunks")
    if not 0 <= index < upload.total_chunks:
        raise HTTPException(status_code=416, detail=f"Chunk index must be 0..{upload.total_chunks - 1}")

    limit = min(upload.chunk_size, settings.max_chunk_bytes) + CHUNK_ENDPOINT_SLACK
    declared = request.headers.get("content-length")
    if declared and int(declared) > limit:
        raise HTTPException(status_code=413, detail="Chunk exceeds the negotiated chunk size")

    folder = parts_dir(upload_id)
    folder.mkdir(parents=True, exist_ok=True)
    part_path = folder / f"{index:08d}.part"
    tmp_path = part_path.with_suffix(".tmp")

    written = 0
    try:
        with tmp_path.open("wb") as fh:
            async for block in request.stream():
                written += len(block)
                if written > limit:
                    raise HTTPException(status_code=413, detail="Chunk exceeds the negotiated chunk size")
                fh.write(block)
        if written == 0:
            raise HTTPException(status_code=400, detail="Empty chunk")
        tmp_path.replace(part_path)
    except HTTPException:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    existing = (
        await session.execute(
            select(UploadPart).where(UploadPart.upload_id == upload_id, UploadPart.part_index == index)
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(UploadPart(upload_id=upload_id, part_index=index, size_bytes=written))
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            upload = await session.get(Upload, upload_id)
            if upload is None:
                raise HTTPException(status_code=404, detail="Upload not found") from None
    else:
        existing.size_bytes = written

    # JSON columns need a fresh list so SQLAlchemy sees the change.
    received = sorted(set(upload.received_chunks or []) | {index})
    upload.received_chunks = received
    await session.commit()

    return {
        "upload_id": upload_id,
        "index": index,
        "size": written,
        "received": len(received),
        "total": upload.total_chunks,
        "missing": _missing(upload),
    }


@router.post("/{upload_id}/complete", response_model=UploadCompleteOut)
async def complete_upload(
    upload_id: str, session: AsyncSession = Depends(get_session)
) -> UploadCompleteOut:
    """Concatenate the parts in order and validate the resulting video."""
    upload = await session.get(Upload, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="Upload not found")

    if upload.status == "ready" and upload.source_path and Path(upload.source_path).exists():
        info = await ffmpeg.probe(Path(upload.source_path))
        return UploadCompleteOut(
            upload=_to_out(upload),
            duration_s=info.duration_s,
            width=info.width,
            height=info.height,
        )
    if upload.status != "uploading":
        raise HTTPException(status_code=409, detail=f"Upload is '{upload.status}'")

    missing = _missing(upload)
    if missing:
        raise HTTPException(
            status_code=409,
            detail={"message": "Upload incomplete", "missing_chunks": missing},
        )

    folder = parts_dir(upload_id)
    ext = Path(upload.filename).suffix.lower() or ".mp4"
    target = upload_dir(upload_id) / f"source{ext}"
    tmp = target.with_suffix(ext + ".assembling")

    try:
        with tmp.open("wb") as out:
            for index in range(upload.total_chunks):
                part = folder / f"{index:08d}.part"
                if not part.exists():
                    raise HTTPException(status_code=409, detail=f"Missing part {index} on disk")
                with part.open("rb") as fh:
                    shutil.copyfileobj(fh, out, length=1024 * 1024)
        tmp.replace(target)
    except HTTPException:
        tmp.unlink(missing_ok=True)
        raise

    actual = target.stat().st_size
    if upload.size_bytes and abs(actual - upload.size_bytes) > 1024:
        upload.error = f"Assembled {actual} bytes, expected {upload.size_bytes}"

    try:
        info = await ffmpeg.probe(target)
    except ffmpeg.FFmpegError as exc:
        upload.status = "failed"
        detail = f"{exc}: {exc.stderr}".strip().rstrip(":").strip()
        upload.error = detail
        await session.commit()
        raise HTTPException(status_code=422, detail="The uploaded file is not a readable video") from exc

    upload.source_path = str(target)
    upload.status = "ready"
    await session.commit()

    # Parts are no longer needed once assembled.
    shutil.rmtree(folder, ignore_errors=True)

    return UploadCompleteOut(
        upload=_to_out(upload),
        duration_s=info.duration_s,
        width=info.width,
        height=info.height,
    )
