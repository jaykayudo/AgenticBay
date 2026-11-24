"""Background work runs in Celery, not in the web process (D-27, GAP-SYS-02)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from app.core.celery_app import TASK_MODULES, celery_app
from app.core.config import settings
from app.main import app, lifespan
from app.tasks.schedule import build_beat_schedule

FORMER_LOOPS = {
    "invoices.expire",
    "wallets.sync_balances",
    "escrow.reconcile_locked",
    "agents.health_check",
    "api_keys.expire",
    "audit.cleanup",
}


async def test_web_lifespan_starts_no_background_tasks() -> None:
    before = asyncio.all_tasks()
    with patch("app.main.run_startup_checks", AsyncMock()):
        async with lifespan(app):
            started = asyncio.all_tasks() - before
    assert started == set()


def test_every_former_loop_is_on_the_beat_schedule_as_beat() -> None:
    schedule = build_beat_schedule(settings)
    assert FORMER_LOOPS <= schedule.keys()
    assert all(entry["kwargs"] == {"_trigger": "BEAT"} for entry in schedule.values())
    assert schedule["agents.health_check"]["schedule"] == timedelta(
        seconds=settings.TASK_AGENTS_HEALTH_SECONDS
    )


def test_every_scheduled_task_is_registered_through_the_include_list() -> None:
    celery_app.loader.import_default_modules()
    assert all(module.startswith("app.tasks.") for module in TASK_MODULES)
    assert build_beat_schedule(settings).keys() <= celery_app.tasks.keys()
