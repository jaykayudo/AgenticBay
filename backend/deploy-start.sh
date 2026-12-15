#!/usr/bin/env bash
# Start the whole backend in one place (all-in-one deployment without Docker: a PaaS
# such as Render, or a VPS under systemd). Build first with deploy-build.sh.
#   bash backend/deploy-start.sh
#
#   1. Migrate the database (alembic upgrade head).
#   2. Run the startup checks once (admin secret, market data, chain configs, email
#      delivery, the database's network mode), so a misconfiguration fails here with
#      one clear error before anything starts.
#   3. Start the Celery worker with embedded beat, the chain indexers and the API.
#   4. Supervise them: if any process exits, stop the rest and exit non-zero so the
#      platform (or systemd's Restart=) restarts everything. SIGTERM is passed on.
#
# Exactly one instance: beat runs inside the worker (-B), so two instances run two beats.
#
# Optional:
#   PORT                (default 8080) the API port; PaaS platforms set it.
#   HOST                (default 0.0.0.0) use 127.0.0.1 behind a reverse proxy on the same host.
#   FORWARDED_ALLOW_IPS (default *) proxies trusted for X-Forwarded-*; on a VPS whose API
#                       port is reachable directly, set it to the proxy's address.
#   CELERY_CONCURRENCY  (default 2) the worker's child processes.
set -euo pipefail

cd "$(dirname "$0")"

BIN=.venv/bin
if [ ! -x "$BIN/python" ]; then
  echo "[start] $PWD/$BIN is missing: run deploy-build.sh first." >&2
  exit 1
fi

log() { echo "[start] $*"; }

# ── 1. Migrations ─────────────────────────────────────────────────────────────
log "migrating the database"
"$BIN/alembic" upgrade head

# ── 2. Startup checks ─────────────────────────────────────────────────────────
# Every process runs these again itself; this pass only fails fast with one message.
log "running startup checks"
"$BIN/python" - <<'PY'
import asyncio
import sys

from app.core.startup import StartupCheckError, run_startup_checks

try:
    asyncio.run(run_startup_checks())
except StartupCheckError as exc:
    print(f"[start] startup check failed: {exc}", file=sys.stderr)
    sys.exit(1)
print("[start] startup checks passed")
PY

# ── 3. Processes ──────────────────────────────────────────────────────────────
pids=()

log "starting the Celery worker (queues default, settlement, notifications) with beat"
"$BIN/celery" -A app.worker worker -B -s "${TMPDIR:-/tmp}/celerybeat-schedule" \
  -Q default,settlement,notifications \
  --concurrency="${CELERY_CONCURRENCY:-2}" --loglevel=INFO &
pids+=($!)

log "starting the chain indexers"
"$BIN/python" -m app.indexers &
pids+=($!)

log "starting the API on ${HOST:-0.0.0.0}:${PORT:-8080}"
"$BIN/uvicorn" app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8080}" \
  --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}" &
pids+=($!)

# ── 4. Supervision ────────────────────────────────────────────────────────────
stop_all() {
  kill -TERM "${pids[@]}" 2>/dev/null || true
  wait || true
}
trap 'log "SIGTERM received: stopping every process"; stop_all; exit 0' TERM INT

wait -n || true
log "a process exited; stopping the others so the instance restarts"
stop_all
exit 1
