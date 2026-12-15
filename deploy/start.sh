#!/bin/sh
# One container: the API listens on loopback only, the web server is the only public port.
set -eu
python -c "
import uvicorn
from api.app import create_app, services_from_env
uvicorn.run(create_app(services_from_env()), host='127.0.0.1', port=8000, log_level='info')
" &
api=$!
cd /app/web
THALLO_API_ORIGIN=http://127.0.0.1:8000 HOSTNAME=0.0.0.0 PORT="${PORT:-3000}" NODE_ENV=production node server.mjs &
web=$!
# If either process dies, stop the container so the platform restarts it.
while kill -0 "$api" 2>/dev/null && kill -0 "$web" 2>/dev/null; do sleep 5; done
kill "$api" "$web" 2>/dev/null || true
exit 1
