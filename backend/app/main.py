from __future__ import annotations

import importlib.util
import logging
import shutil
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .db import init_db
from .routers import chat, uploads
from .services.planner import available_music
from .services.render import LOOKS, XFADE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("cutchat")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    if shutil.which(settings.ffmpeg_bin) is None:
        log.warning(
            "FFmpeg not found ('%s'). Rendering will fail until it is installed.",
            settings.ffmpeg_bin,
        )
    if importlib.util.find_spec("faster_whisper") is None:
        log.warning("faster-whisper not installed: silence-only editing, no captions.")
    log.info("API ready. Media root: %s", settings.media_path)
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Length", "Content-Range", "Accept-Ranges"],
)

app.include_router(uploads.router)
app.include_router(chat.router)


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "ffmpeg": shutil.which(settings.ffmpeg_bin) is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "llm_planner": bool(settings.llm_base_url),
        "music_tracks": sorted(available_music()),
        "beat_sync": True,
        "looks": list(LOOKS),
        "transitions": list(XFADE),
        "database": settings.database_url.split("@")[-1],
    }


@app.get("/")
async def root() -> dict:
    return {"name": settings.app_name, "docs": "/docs", "health": "/api/health"}
