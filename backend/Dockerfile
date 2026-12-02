# CutChat backend: the FastAPI API and the render worker share one container
# because they share one media volume (uploads in, renders out).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    MEDIA_ROOT=/data/media \
    FFMPEG_BIN=/usr/bin/ffmpeg \
    FFPROBE_BIN=/usr/bin/ffprobe \
    WHISPER_MODEL=small \
    WHISPER_DEVICE=cpu \
    WHISPER_COMPUTE_TYPE=int8

# ffmpeg pulls in libass; the fonts matter because captions ask for Arial and
# a headless image with no fonts renders them as boxes.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-dejavu-core \
        fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# The heavy layer (faster-whisper / ctranslate2) only rebuilds when the pins change.
# Unlike the local one-command setup, a hosted build wants captions available.
COPY requirements.txt requirements-optional.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-optional.txt

COPY . .
RUN chmod +x docker-entrypoint.sh && mkdir -p /data/media

EXPOSE 8000
CMD ["/bin/bash", "docker-entrypoint.sh"]
