"""`@tracked_task`: a Celery task that records every run in `task_runs` (D-27).

Rules every task follows: idempotent, guarded updates or `FOR UPDATE SKIP LOCKED`,
and no DB transaction held open across an RPC call.
"""

from __future__ import annotations

import enum
import secrets
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from celery import Task
from sqlalchemy import update

from app.core.celery_app import QUEUE_DEFAULT, celery_app, run_async
from app.core.database import AsyncSessionLocal
from app.core.redis import get_redis
from app.models.task_runs import TaskRun

_LOCK_PREFIX = "task_lock"
_MAX_ERROR_CHARS = 4000
# Release the lock only if we still hold it (it may have expired and been retaken).
_RELEASE_LOCK = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end
return 0
"""


class TaskTrigger(enum.StrEnum):
    """Why a task ran."""

    BEAT = "BEAT"  # the beat schedule
    MANUAL = "MANUAL"  # an operator or a direct call
    EVENT = "EVENT"  # something happened (for example an outbox commit)


class TaskRunStatus(enum.StrEnum):
    """How a task run ended (RUNNING while in progress)."""

    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class TaskSkipped(Exception):  # noqa: N818 - reads as a status, not an error
    """Raise from a task to record the run as SKIPPED with this reason."""


AsyncTaskFn = Callable[..., Awaitable[Any]]


def _result_json(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    return {"value": value}


async def _start_run(name: str, celery_id: str | None, trigger: str, attempt: int) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        run = TaskRun(
            task_name=name,
            celery_task_id=celery_id,
            trigger=trigger,
            status=TaskRunStatus.RUNNING,
            started_at=datetime.now(UTC),
            attempt=attempt,
        )
        db.add(run)
        await db.commit()
        return run.id


async def _finish_run(
    run_id: uuid.UUID,
    status: TaskRunStatus,
    started: float,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(TaskRun)
            .where(TaskRun.id == run_id)
            .values(
                status=status,
                finished_at=datetime.now(UTC),
                duration_ms=int((time.monotonic() - started) * 1000),
                error=error[:_MAX_ERROR_CHARS] if error else None,
                result=result,
            )
        )
        await db.commit()


async def run_tracked(
    name: str,
    fn: AsyncTaskFn,
    *,
    trigger: str = TaskTrigger.MANUAL,
    celery_task_id: str | None = None,
    attempt: int = 1,
    lock_seconds: int | None = 600,
    args: tuple[Any, ...] = (),
    kwargs: dict[str, Any] | None = None,
) -> Any:
    """Run `fn` and record it in task_runs. Overlapping runs of the same task are SKIPPED.

    `lock_seconds` bounds how long a run may hold the overlap lock (None: no lock).
    Failures are recorded and re-raised so Celery and Flower see them.
    """
    started = time.monotonic()
    redis = await get_redis()
    lock_key = f"{_LOCK_PREFIX}:{name}"
    token = secrets.token_hex(8)
    if lock_seconds is not None and not await redis.set(lock_key, token, nx=True, ex=lock_seconds):
        run_id = await _start_run(name, celery_task_id, trigger, attempt)
        await _finish_run(
            run_id, TaskRunStatus.SKIPPED, started, error="previous run still in progress"
        )
        return None

    try:
        run_id = await _start_run(name, celery_task_id, trigger, attempt)
        try:
            value = await fn(*args, **(kwargs or {}))
        except TaskSkipped as skipped:
            await _finish_run(run_id, TaskRunStatus.SKIPPED, started, error=str(skipped))
            return None
        except Exception:
            await _finish_run(run_id, TaskRunStatus.FAILED, started, error=traceback.format_exc())
            raise
        await _finish_run(run_id, TaskRunStatus.SUCCESS, started, result=_result_json(value))
        return value
    finally:
        if lock_seconds is not None:
            await redis.eval(_RELEASE_LOCK, 1, lock_key, token)  # type: ignore[misc]


def tracked_task(
    name: str, *, queue: str = QUEUE_DEFAULT, lock_seconds: int | None = 600
) -> Callable[[AsyncTaskFn], Task]:
    """Turn an async function into a Celery task named `name` that writes task_runs rows.

    Callers pass `_trigger="BEAT"|"EVENT"` (default MANUAL); the beat schedule does.
    The async function stays reachable as `task.run_async_fn` for tests.
    """

    def decorate(fn: AsyncTaskFn) -> Task:
        celery_app.conf.task_routes[name] = {"queue": queue}

        @celery_app.task(name=name, bind=True)
        def task(self: Task, *args: Any, _trigger: str = TaskTrigger.MANUAL, **kwargs: Any) -> Any:
            return run_async(
                run_tracked(
                    name,
                    fn,
                    trigger=_trigger,
                    celery_task_id=self.request.id,
                    attempt=self.request.retries + 1,
                    lock_seconds=lock_seconds,
                    args=args,
                    kwargs=kwargs,
                )
            )

        task.run_async_fn = fn
        return task

    return decorate
