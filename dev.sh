#!/usr/bin/env bash
# Run backend (with reload) and Vite dev server together. Ctrl+C stops both.
set -euo pipefail
cd "$(dirname "$0")"
.venv/bin/uvicorn backend.app:app --reload --reload-dir backend --port 8000 &
BACKEND=$!
trap 'kill $BACKEND 2>/dev/null' EXIT
npm --prefix frontend run dev -- --host
