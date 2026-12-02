#!/usr/bin/env bash
# One container, two processes: the API that accepts uploads and the worker
# that renders them. They must see the same MEDIA_ROOT, so they cannot be
# split across hosts without moving media to object storage first.
set -uo pipefail

PORT="${PORT:-8000}"
export MEDIA_ROOT="${MEDIA_ROOT:-/data/media}"
mkdir -p "$MEDIA_ROOT"

python -m app.worker &
WORKER_PID=$!

uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips='*' &
API_PID=$!

echo "CutChat: api pid $API_PID on :$PORT, worker pid $WORKER_PID, media $MEDIA_ROOT"

shutdown() {
  kill -TERM "$API_PID" "$WORKER_PID" 2>/dev/null || true
  wait "$API_PID" "$WORKER_PID" 2>/dev/null || true
}
trap shutdown TERM INT

# If either process dies the platform should restart the container, so exit
# instead of leaving a half-working deployment behind.
wait -n "$API_PID" "$WORKER_PID"
STATUS=$?
shutdown
exit "$STATUS"
