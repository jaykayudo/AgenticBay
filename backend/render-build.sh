#!/usr/bin/env bash
# Build the backend for Render (native Python runtime). Render's Build Command:
#   bash render-build.sh          (Root Directory: backend)
#
#   1. Check the Python Render installed matches PYTHON_VERSION.
#   2. Install a pinned uv.
#   3. Install the exact locked dependencies into backend/.venv (no dev extras),
#      with Render's own Python and bytecode compiled ahead of time (faster cold starts).
#   4. Verify the result: dependency consistency, the key imports, a single Alembic
#      head, and that render-start.sh parses.
#
# No database or Redis access here: migrations and startup checks run in render-start.sh.
#
# Optional: UV_VERSION (default below; keep it close to the uv you use locally).
set -euo pipefail

cd "$(dirname "$0")"

UV_VERSION="${UV_VERSION:-0.10.11}"
VENV_PY=.venv/bin/python

log() { echo "[build] $*"; }

# ── 1. Python ─────────────────────────────────────────────────────────────────
PYTHON="$(command -v python3 || command -v python)"
ACTUAL="$("$PYTHON" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
log "Python $ACTUAL at $PYTHON"
if [ -n "${PYTHON_VERSION:-}" ]; then
  # Compare as many parts as PYTHON_VERSION gives (3.13 or 3.13.12).
  case "$ACTUAL" in
    "$PYTHON_VERSION" | "$PYTHON_VERSION".*) ;;
    *)
      echo "[build] Python $ACTUAL doesn't match PYTHON_VERSION=$PYTHON_VERSION" >&2
      exit 1
      ;;
  esac
else
  log "PYTHON_VERSION isn't set: Render's default Python is used. Set it to your local version."
fi

# ── 2. uv ─────────────────────────────────────────────────────────────────────
log "installing uv $UV_VERSION"
"$PYTHON" -m pip install --quiet --disable-pip-version-check "uv==$UV_VERSION"
UV="$("$PYTHON" -m uv find-uv-bin 2>/dev/null || command -v uv || true)"
if [ -z "$UV" ]; then
  echo "[build] uv was installed but its binary can't be found" >&2
  exit 1
fi

# ── 3. Dependencies ───────────────────────────────────────────────────────────
# Never let uv download its own Python: it would live outside the project directory,
# which isn't guaranteed to exist at runtime. Use the interpreter Render installed.
export UV_PYTHON_DOWNLOADS=never
log "installing locked dependencies into .venv"
"$UV" sync --frozen --no-dev --compile-bytecode --python "$PYTHON"

# ── 4. Verify ─────────────────────────────────────────────────────────────────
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

log "checking render-start.sh"
bash -n render-start.sh

log "done"
