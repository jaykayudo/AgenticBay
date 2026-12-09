"""The Celery application (D-27): broker, queues and the async bridge.

Producers (the web app, outbox hooks) import `celery_app` from here and send by
task name. The worker entrypoint is `app.worker`, which also imports the task
modules and wires the process signals.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Coroutine
from typing import Any, TypeVar

from celery import Celery
from kombu.entity import Queue

from app.core.config import settings

T = TypeVar("T")

QUEUE_DEFAULT = "default"
QUEUE_SETTLEMENT = "settlement"  # on-chain transfers (Phase 8); own queue so payouts never wait
QUEUE_NOTIFICATIONS = "notifications"  # email and push (Phase 3)

# Every module that defines tasks. Each worker process imports these itself, so tasks
# register even when processes are spawned rather than forked (macOS).
TASK_MODULES = [
    "app.tasks.agent_health_tasks",
    "app.tasks.api_key_tasks",
    "app.tasks.chain_tasks",
    "app.tasks.settlement_tasks",
    "app.tasks.invoice_tasks",
    "app.tasks.maintenance_tasks",
    "app.tasks.market_data_tasks",
    "app.tasks.notification_tasks",
    "app.tasks.outbox_tasks",
    "app.tasks.session_tasks",
]

celery_app = Celery("agentic_bay", broker=settings.REDIS_URL, include=TASK_MODULES)
celery_app.conf.update(
    task_default_queue=QUEUE_DEFAULT,
    task_queues=(Queue(QUEUE_DEFAULT), Queue(QUEUE_SETTLEMENT), Queue(QUEUE_NOTIFICATIONS)),
    # Filled by @tracked_task: task name -> {"queue": ...}
    task_routes={},
    # Results live in task_runs (Postgres), not in the broker.
    task_ignore_result=True,
    # Tasks are idempotent, so redelivery after a worker crash is safe.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
)

_loops: dict[int, asyncio.AbstractEventLoop] = {}


def process_event_loop() -> asyncio.AbstractEventLoop:
    """This process's long-lived event loop (one per worker process, created on first use).

    Async clients (asyncpg, redis) bind to the loop that opened them, so every task in
    a process must run on the same loop.
    """
    pid = os.getpid()
    loop = _loops.get(pid)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _loops[pid] = loop
    return loop


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to completion on this process's event loop (from a sync Celery task)."""
    return process_event_loop().run_until_complete(coro)
