#!/bin/sh
set -e
cd "$(dirname "$0")"
export REDIS_URL=redis://localhost:16379
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES
docker start pmp-redis >/dev/null
.venv/bin/rq worker packages -u "$REDIS_URL" &
WORKER=$!
trap 'kill $WORKER 2>/dev/null' EXIT INT TERM
.venv/bin/uvicorn backend.app:app --port 8765
