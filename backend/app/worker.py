"""Celery worker and beat entrypoint: `celery -A app.worker worker|beat`.

Sets the worker-only database mode, installs the beat schedule (task modules are
imported through `celery_app`'s include list), and runs the startup checks (email delivery, deployment mode) before any work.
"""

from __future__ import annotations

import os

# Workers use NullPool: no pooled connection survives a fork or crosses event loops.
# Must be set before app settings are imported.
os.environ.setdefault("DB_NULL_POOL", "true")

import logging  # noqa: E402

from celery.signals import beat_init, worker_init, worker_process_init  # noqa: E402

from app.core.celery_app import celery_app, process_event_loop, run_async  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.startup import StartupCheckError, run_startup_checks  # noqa: E402
from app.tasks.schedule import build_beat_schedule  # noqa: E402

logger = logging.getLogger(__name__)

celery_app.conf.beat_schedule = build_beat_schedule(settings)

__all__ = ["celery_app"]


def _guard(process: str) -> None:
    """Run the startup checks; exit the process if they fail."""
    try:
        run_async(run_startup_checks())
    except StartupCheckError as exc:
        logger.critical("%s refused to start: %s", process, exc)
        # Celery swallows Exception from signal handlers; SystemExit stops the process.
        raise SystemExit(1) from exc


@worker_init.connect
def _check_worker(**_: object) -> None:
    _guard("worker")


@beat_init.connect
def _check_beat(**_: object) -> None:
    _guard("beat")


@worker_process_init.connect
def _init_worker_process(**_: object) -> None:
    # Each forked process gets its own event loop; nothing async is inherited.
    process_event_loop()
