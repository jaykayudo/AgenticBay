#!/bin/sh
# Container entrypoint: one role per container (docker-compose.prod.yml), or any other
# command as given (docker-compose.yml's `celery ...`, `bash`, `alembic ...`).
#
#   migrate   alembic upgrade head, then the startup checks; exits 0 when both pass.
#   api       uvicorn on $PORT (default 8080), trusting X-Forwarded-* from the proxy.
#   worker    Celery worker on the default, settlement and notifications queues.
#   beat      Celery beat. Exactly one per deployment, or every task runs twice.
#   indexers  the chain indexers.
#
# Optional: PORT, FORWARDED_ALLOW_IPS (default *: only the proxy can reach the API port),
# CELERY_CONCURRENCY (default 2).
set -e

case "${1:-api}" in
  migrate)
    echo "[migrate] alembic upgrade head"
    alembic upgrade head
    echo "[migrate] startup checks"
    exec python - <<'PY'
import asyncio
import sys

from app.core.startup import StartupCheckError, run_startup_checks

try:
    asyncio.run(run_startup_checks())
except StartupCheckError as exc:
    print(f"[migrate] startup check failed: {exc}", file=sys.stderr)
    sys.exit(1)
print("[migrate] startup checks passed")
PY
    ;;
  api)
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" \
      --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
    ;;
  worker)
    exec celery -A app.worker worker -Q default,settlement,notifications \
      --concurrency="${CELERY_CONCURRENCY:-2}" --loglevel=INFO
    ;;
  beat)
    exec celery -A app.worker beat -s /tmp/celerybeat-schedule --loglevel=INFO
    ;;
  indexers)
    exec python -m app.indexers
    ;;
  *)
    exec "$@"
    ;;
esac
