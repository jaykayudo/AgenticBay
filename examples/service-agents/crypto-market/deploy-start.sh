#!/usr/bin/env bash
# Start the crypto-market agent in production without Docker (a PaaS such as Render, or a
# VPS under systemd). Build first with deploy-build.sh.
#   bash examples/service-agents/crypto-market/deploy-start.sh
#
# One process with one worker: sessions live in memory (src/session_manager.py), so a
# second worker or instance wouldn't know the sessions the first one opened. Run exactly
# one instance; give it a bigger machine rather than more copies.
#
# Settings come from the environment, or from .env in this folder (src/config.py).
# Required: ORCHESTRATOR_API_KEY, ANTHROPIC_API_KEY. Set CMC_API_KEY too: without it the
# agent starts, but /health reports it and market actions fail (CMC_KEYLESS=true is
# for development only).
#
# Optional:
#   PORT                (default 7004) PaaS platforms set it. Exported, so the agent's own
#                       settings agree with the port uvicorn listens on.
#   HOST                (default 0.0.0.0) use 127.0.0.1 behind a reverse proxy on the same host.
#   FORWARDED_ALLOW_IPS (default *) proxies trusted for X-Forwarded-*; on a VPS whose port
#                       is reachable directly, set it to the proxy's address.
set -euo pipefail

cd "$(dirname "$0")"

BIN=.venv/bin
if [ ! -x "$BIN/uvicorn" ]; then
  echo "[start] $PWD/$BIN is missing: run deploy-build.sh first." >&2
  exit 1
fi

export PORT="${PORT:-7004}"
HOST="${HOST:-0.0.0.0}"

# Load the settings once, so a missing key fails here with one clear message.
"$BIN/python" - <<'PY'
import sys

from pydantic import ValidationError

try:
    from src.config import settings  # noqa: F401
except ValidationError as exc:
    names = ", ".join(str(error["loc"][0]) for error in exc.errors())
    print(f"[start] missing or invalid settings: {names} (set them in the environment or .env)",
          file=sys.stderr)
    sys.exit(1)
print("[start] settings ok")
PY

echo "[start] crypto-market agent on $HOST:$PORT"
exec "$BIN/uvicorn" src.main:app --host "$HOST" --port "$PORT" --workers 1 \
  --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
