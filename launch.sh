#!/usr/bin/env bash
# Run the backend and the web app together, without Docker. Ctrl-C stops both.
#
#   backend  http://localhost:8080  (backend/start: migrate, API, worker, beat, indexers)
#   web      http://localhost:3000  (npm run dev)
#
# Usage: ./launch.sh                 MODE=demo (default)
#        MODE=testnet ./launch.sh    any mode with a backend/.env.<mode>
#        MODE=local ./launch.sh      backend/.env alone when there's no backend/.env.local
#
# Postgres and Redis must already be running (./start.sh sets everything up from
# scratch in Docker; `make up-local-db` starts just Postgres).
set -euo pipefail

cd "$(dirname "$0")"

MODE="${MODE:-demo}"

# LOCAL is what backend/.env alone configures, so backend/.env.local is optional.
START_MODE="$MODE"
if [ ! -f "backend/.env.${MODE}" ]; then
  if [ "$MODE" = "local" ]; then
    START_MODE=""
  else
    echo "backend/.env.${MODE} is missing: copy backend/.env.${MODE}.example and fill it in." >&2
    exit 1
  fi
fi

if [ ! -d web/node_modules ]; then
  echo "[web] installing dependencies…"
  (cd web && npm install)
fi

# The web app talks to the backend on 8080 unless you point it elsewhere.
export NEXT_PUBLIC_API_URL="${NEXT_PUBLIC_API_URL:-http://localhost:8080}"

# Stop the children when this script stops; backend/start then stops its own.
trap 'trap - INT TERM EXIT; pkill -TERM -P $$ 2>/dev/null; wait 2>/dev/null' INT TERM EXIT

./backend/start ${START_MODE:+"$START_MODE"} &
backend=$!

(cd web && exec npm run dev -- --port 3000) 2>&1 |
  awk '{ print "[web] " $0; fflush() }' &
web=$!

echo "Mode: ${MODE}. Backend http://localhost:8080, web http://localhost:3000. Ctrl-C to stop."

# Stop both when either one exits (bash 3.2 on macOS has no `wait -n`).
while kill -0 "$backend" 2>/dev/null && kill -0 "$web" 2>/dev/null; do
  sleep 1
done
echo "A process exited; stopping the rest." >&2
