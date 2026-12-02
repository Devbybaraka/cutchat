#!/usr/bin/env bash
# CutChat: set up and start the API, the render worker and the web UI locally.
# Usage:  ./start-local.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"
LOG_DIR="$ROOT/.local-logs"

api_pid=""
worker_pid=""
web_pid=""

fail() {
  echo "" >&2
  echo "$1" >&2
  exit 1
}

# ---------------------------------------------------------------- Python + venv
PYTHON="$(command -v python3 || command -v python || true)"
[ -n "$PYTHON" ] || fail "Python 3.11+ was not found. Install it, then run this again."

VENV="$BACKEND/.venv"
if [ -x "$VENV/Scripts/python.exe" ]; then        # Windows layout
  VPY="$VENV/Scripts/python.exe"
elif [ -x "$VENV/bin/python" ]; then              # macOS / Linux layout
  VPY="$VENV/bin/python"
else
  echo "[setup] creating backend/.venv ..."
  "$PYTHON" -m venv "$VENV" || fail "Could not create the virtual environment."
  if [ -x "$VENV/Scripts/python.exe" ]; then VPY="$VENV/Scripts/python.exe"; else VPY="$VENV/bin/python"; fi
fi

# ------------------------------------------------------------- Python packages
echo "[setup] checking Python dependencies ..."
if ! "$VPY" -c "import fastapi, uvicorn, sqlalchemy, aiosqlite, pydantic_settings, multipart, httpx" >/dev/null 2>&1; then
  echo "[setup] installing backend/requirements.txt ..."
  "$VPY" -m pip install --disable-pip-version-check -r "$BACKEND/requirements.txt" \
    || fail "pip install failed. Check your internet connection and Python version."
fi

# ------------------------------------------------------------------- env files
"$VPY" "$BACKEND/scripts/bootstrap_env.py" || fail "Could not create backend/.env / frontend/.env.local."

# ---------------------------------------------------------------- Node + deps
command -v npm >/dev/null 2>&1 || fail "Node.js 20+ was not found. Install it from https://nodejs.org, then run this again."
if [ ! -d "$FRONTEND/node_modules" ]; then
  echo "[setup] installing frontend packages (npm install) ..."
  ( cd "$FRONTEND" && npm install ) || fail "npm install failed."
fi

# -------------------------------------------------------------------- start up
mkdir -p "$LOG_DIR"
echo "[run] starting the API (:8000), the worker and the web UI (:3000) ..."
echo "      logs: $LOG_DIR/{api,worker,web}.log"

( cd "$BACKEND" && exec "$VPY" -m uvicorn app.main:app --reload --port 8000 ) >"$LOG_DIR/api.log" 2>&1 &
api_pid=$!
( cd "$BACKEND" && exec "$VPY" -m app.worker ) >"$LOG_DIR/worker.log" 2>&1 &
worker_pid=$!
( cd "$FRONTEND" && exec npm run dev ) >"$LOG_DIR/web.log" 2>&1 &
web_pid=$!

cleanup() {
  echo ""
  echo "[stop] shutting down ..."
  kill "$api_pid" "$worker_pid" "$web_pid" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM

echo ""
echo "CutChat is starting:"
echo "  API    http://127.0.0.1:8000/api/health   (interactive docs: /docs)"
echo "  Web    http://localhost:3000"
echo "  Worker turns queued edits into MP4s"
echo ""
echo "Database: SQLite at backend/cutchat.db unless DATABASE_URL says otherwise."
echo "Captions/filler removal need the optional extra (one-off, ~1 GB):"
echo "  $VPY -m pip install -r backend/requirements-optional.txt"
echo ""
echo "Press Ctrl+C to stop all three."

wait
