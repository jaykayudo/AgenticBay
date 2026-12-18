#!/usr/bin/env bash
# Build the backend for a deployment without Docker (a PaaS build step such as Render's
# Build Command, or a plain VPS). Run from anywhere:
#   bash backend/deploy-build.sh
#
#   1. Find uv: the one on PATH, or a pinned uv installed into a throwaway venv.
#   2. Install the exact locked dependencies into backend/.venv (no dev extras), on the
#      Python named in .python-version, with bytecode compiled ahead of time.
#   3. Verify the result: dependency consistency, the key imports, a single Alembic
#      head, and that deploy-start.sh parses.
#
# No database or Redis access here: migrations and startup checks run in deploy-start.sh.
#
# Optional: UV_VERSION, the uv to install when none is on PATH (default below).
set -euo pipefail

cd "$(dirname "$0")"

UV_VERSION="${UV_VERSION:-0.10.11}"
VENV_PY=.venv/bin/python

log() { echo "[build] $*"; }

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
  TOOLS="$(mktemp -d)"
  trap 'rm -rf "$TOOLS"' EXIT
  log "installing uv $UV_VERSION"
  "$PYTHON" -m venv "$TOOLS"
  "$TOOLS/bin/pip" install --quiet --disable-pip-version-check "uv==$UV_VERSION"
  UV="$TOOLS/bin/uv"
fi

# ── 2. Dependencies ───────────────────────────────────────────────────────────
# uv uses the Python in .python-version: an installed one when it matches, otherwise it
# downloads it into backend/.python, inside the project, so it is still there at runtime.
export UV_PYTHON_INSTALL_DIR="$PWD/.python"
log "installing locked dependencies into .venv"
"$UV" sync --frozen --no-dev --compile-bytecode
log "$("$VENV_PY" --version) at $(readlink -f "$VENV_PY" 2>/dev/null || echo "$VENV_PY")"

# ── 3. Verify ─────────────────────────────────────────────────────────────────
log "checking installed dependencies are consistent"
"$UV" pip check --python "$VENV_PY"

log "checking key imports"
"$VENV_PY" - <<'PY'
import importlib

# Third-party packages every process needs. The app's own modules aren't imported:
# they load Settings, which belongs to the start step.
for name in (
    "fastapi", "uvicorn", "sqlalchemy", "asyncpg", "psycopg2", "alembic", "redis",
    "celery", "kombu", "anthropic", "voyageai", "stellar_sdk", "web3", "resend",
    "circle.web3.developer_controlled_wallets", "pywebpush", "pyotp", "argon2",
):
    importlib.import_module(name)
print("[build] imports ok")
PY

log "compiling app bytecode"
"$VENV_PY" -m compileall -q app alembic

log "checking Alembic has a single head"
HEADS="$(.venv/bin/alembic heads 2>/dev/null | grep -c '(head)' || true)"
if [ "$HEADS" != "1" ]; then
  echo "[build] expected 1 Alembic head, found $HEADS: merge the migration branches first" >&2
  .venv/bin/alembic heads >&2 || true
  exit 1
fi

log "checking deploy-start.sh"
bash -n deploy-start.sh

log "done"
