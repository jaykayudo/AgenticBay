#!/usr/bin/env bash
# Run the example service agents locally (no Docker), each on its own port, with
# --reload. Output is prefixed with the agent's name. Ctrl-C stops all of them.
#
#   document-summarizer  http://localhost:7003
#   research             http://localhost:7001
#   web-scraper          http://localhost:7002
#
# Ports 7003 and 7004 are free for the next agents: add them to AGENTS below.
#
# Usage: ./launch.sh                      every agent
#        ./launch.sh research web-scraper only these
#
# Each agent gets its own .venv (created with uv, dependencies from
# requirements.txt) and needs a .env: a missing one is copied from .env.example,
# but ORCHESTRATOR_API_KEY (and ANTHROPIC_API_KEY where used) must be filled in.
set -euo pipefail

cd "$(dirname "$0")"

# name:port, in a fixed order so an agent keeps its port whichever ones you start.
AGENTS="document-summarizer:7003 research:7001 web-scraper:7002"

port_of() {
  local entry
  for entry in $AGENTS; do
    if [ "${entry%%:*}" = "$1" ]; then
      echo "${entry##*:}"
      return 0
    fi
  done
  return 1
}

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required: https://docs.astral.sh/uv/" >&2
  exit 1
fi

if [ "$#" -gt 0 ]; then
  selected="$*"
else
  selected=""
  for entry in $AGENTS; do selected="$selected ${entry%%:*}"; done
fi

# Check every name first, so a typo doesn't leave half the agents running.
for name in $selected; do
  if ! port_of "$name" >/dev/null; then
    echo "Unknown agent: $name (known: $(echo "$AGENTS" | sed 's/:[0-9]*//g'))" >&2
    exit 1
  fi
done

# Stop this script's children (each uvicorn and its log prefixer) when it stops.
trap 'trap - INT TERM EXIT; pkill -TERM -P $$ 2>/dev/null; wait 2>/dev/null' INT TERM EXIT

started=0
for name in $selected; do
  port=$(port_of "$name")
  holder=$(lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | head -n 1 || true)
  if [ -n "$holder" ]; then
    holder="$(basename "$(ps -p "$holder" -o comm= 2>/dev/null)") (pid $holder)"
    echo "[$name] skipped: port $port is in use by $holder." >&2
    if [ "$port" = 7000 ] && [[ "$holder" == ControlCenter* ]]; then
      echo "[$name] That is macOS AirPlay Receiver: turn it off in System Settings > General > AirDrop & Handoff." >&2
    fi
    continue
  fi
  if [ ! -f "$name/.env" ]; then
    cp "$name/.env.example" "$name/.env"
    echo "[$name] created .env from .env.example: fill in its keys, then restart."
  fi
  if [ ! -x "$name/.venv/bin/uvicorn" ]; then
    echo "[$name] creating .venv…"
    uv venv --quiet --python 3.11 "$name/.venv"
  fi
  uv pip install --quiet --python "$name/.venv/bin/python" -r "$name/requirements.txt"

  # PORT is exported too, so the agent's own settings agree with --port.
  (cd "$name" && PORT="$port" exec .venv/bin/uvicorn src.main:app \
    --host 0.0.0.0 --port "$port" --reload) 2>&1 |
    awk -v p="[$name] " '{ print p $0; fflush() }' &
  echo "[$name] starting on http://localhost:$port"
  started=$((started + 1))
done

if [ "$started" -eq 0 ]; then
  echo "No agent started." >&2
  exit 1
fi
echo "Ctrl-C to stop."
wait
