#!/bin/sh
set -e
if [ -z "$REDIS_URL" ]; then
  redis-server --daemonize yes --save "" --appendonly no
  export REDIS_URL=redis://localhost:6379
  rq worker packages -u "$REDIS_URL" &
fi
exec uvicorn backend.app:app --host 0.0.0.0 --port 8765
