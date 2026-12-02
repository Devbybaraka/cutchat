from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables / backend/.env."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "CutChat API"

    database_url: str = "postgresql+asyncpg://cutchat:cutchat@localhost:5432/cutchat"
    media_root: Path = Path("./media")

    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"

    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Chunked uploads: the browser is told this size, the server accepts up to
    # `max_chunk_bytes` per part and rejects anything larger.
    chunk_size_bytes: int = 4 * 1024 * 1024
    max_chunk_bytes: int = 16 * 1024 * 1024
    max_upload_bytes: int = 8 * 1024 * 1024 * 1024  # 8 GB

    # Rendering
    output_width: int = 1080
    output_height: int = 1920
    ffmpeg_timeout_s: int = 60 * 30

    worker_poll_interval_s: float = 1.0

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def media_path(self) -> Path:
        root = self.media_root
        if not root.is_absolute():
            root = (Path(__file__).resolve().parent.parent / root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def ensure_dirs(self) -> None:
        for name in ("uploads", "work", "renders", "thumbs"):
            (self.media_path / name).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings


settings = get_settings()
