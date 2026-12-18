#!/usr/bin/env bash
# Build the document-summarizer agent for a deployment without Docker (a PaaS build step such as
# Render's Build Command, or a plain VPS). Run from anywhere:
#   bash examples/service-agents/document-summarizer/deploy-build.sh
#
#   1. Find uv: the one on PATH, or a pinned uv installed into a throwaway venv.
#   2. Create .venv on PYTHON_VERSION and install requirements.txt into it, without the
#      test-only packages, with bytecode compiled ahead of time.
#   3. Verify the result: dependency consistency, the key imports, that src/ compiles,
#      and that deploy-start.sh parses.
#
# No API keys needed here: settings are read when the agent starts.
#
# Optional:
#   PYTHON_VERSION (default 3.11) the Python for .venv. When the machine doesn't have it,
#                  uv downloads it into .python, inside this folder, so it is still there
#                  at runtime.
#   UV_VERSION     (default 0.10.11) the uv to install when none is on PATH.
set -euo pipefail

cd "$(dirname "$0")"

PYTHON_VERSION="${PYTHON_VERSION:-3.11}"
UV_VERSION="${UV_VERSION:-0.10.11}"
VENV_PY=.venv/bin/python
# Third-party packages the agent imports. Its own modules aren't imported: they load
# Settings, which needs the keys, and that belongs to the start step.
IMPORTS="fastapi uvicorn pydantic pydantic_settings httpx websockets dotenv anthropic"

log() { echo "[build] $*"; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ── 1. uv ─────────────────────────────────────────────────────────────────────
# Run it rather than only look it up: a PaaS can put a uv wrapper on PATH without uv
# behind it (Render does for projects without a uv.lock).
if uv --version >/dev/null 2>&1; then
  UV="$(command -v uv)"
  log "using $("$UV" --version) at $UV"
else
  # A throwaway venv avoids "externally managed" system Pythons (Debian, Ubuntu).
  PYTHON="$(command -v python3 || command -v python || true)"
  if [ -z "$PYTHON" ]; then
    echo "[build] neither uv nor python3 is installed: install one of them first" >&2
    exit 1
  fi
  log "installing uv $UV_VERSION"
  "$PYTHON" -m venv "$WORK/tools"
  "$WORK/tools/bin/pip" install --quiet --disable-pip-version-check "uv==$UV_VERSION"
  UV="$WORK/tools/bin/uv"
fi

# ── 2. Dependencies ───────────────────────────────────────────────────────────
export UV_PYTHON_INSTALL_DIR="$PWD/.python"
log "creating .venv on Python $PYTHON_VERSION"
"$UV" venv --quiet --clear --python "$PYTHON_VERSION" .venv
log "$("$VENV_PY" --version) at $(readlink -f "$VENV_PY" 2>/dev/null || echo "$VENV_PY")"

# requirements.txt also lists the test tools (pytest, pytest-asyncio): leave them out.
grep -vE '^[[:space:]]*pytest' requirements.txt > "$WORK/requirements.txt"
log "installing requirements into .venv"
"$UV" pip install --quiet --python "$VENV_PY" --compile-bytecode -r "$WORK/requirements.txt"

# ── 3. Verify ─────────────────────────────────────────────────────────────────
log "checking installed dependencies are consistent"
"$UV" pip check --python "$VENV_PY"

log "checking key imports"
# shellcheck disable=SC2086 # IMPORTS is a word list
"$VENV_PY" -c 'import importlib, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
print("[build] imports ok")' $IMPORTS

log "compiling src bytecode"
"$VENV_PY" -m compileall -q src

log "checking deploy-start.sh"
bash -n deploy-start.sh

log "done"
