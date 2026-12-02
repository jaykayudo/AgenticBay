"""@tracked_task writes one task_runs row per run (D-27)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app.core.celery_app import run_async
from app.core.database import AsyncSessionLocal
from app.core.redis import get_redis
from app.models.task_runs import TaskRun
from app.tasks.maintenance_tasks import prune_task_runs
from app.tasks.tracking import TaskSkipped, run_tracked, tracked_task


@pytest.fixture(autouse=True)
async def clean_task_runs() -> AsyncGenerator[None, None]:
    yield
    async with AsyncSessionLocal() as db:
        await db.execute(delete(TaskRun).where(TaskRun.task_name.like("test.%")))
        await db.commit()


async def runs(name: str) -> list[TaskRun]:
    async with AsyncSessionLocal() as db:
        result = await db.scalars(select(TaskRun).where(TaskRun.task_name == name))
        return list(result)


async def test_success_records_result_and_duration() -> None:
    async def job(count: int) -> dict[str, int]:
        return {"expired": count}

    value = await run_tracked("test.success", job, trigger="BEAT", args=(3,))

    assert value == {"expired": 3}
    (run,) = await runs("test.success")
    assert (run.status, run.trigger, run.result) == ("SUCCESS", "BEAT", {"expired": 3})
    assert run.finished_at is not None and run.duration_ms is not None


async def test_failure_records_the_traceback_and_reraises() -> None:
    async def job() -> None:
        raise RuntimeError("circle down")

    with pytest.raises(RuntimeError):
        await run_tracked("test.failure", job)

    (run,) = await runs("test.failure")
    assert run.status == "FAILED"
    assert "RuntimeError: circle down" in (run.error or "")


async def test_task_skipped_is_recorded_as_skipped() -> None:
    async def job() -> None:
        raise TaskSkipped("nothing to do")

    await run_tracked("test.skipped", job)

    (run,) = await runs("test.skipped")
    assert (run.status, run.error) == ("SKIPPED", "nothing to do")


async def test_overlapping_run_is_skipped_and_lock_is_released() -> None:
    redis = await get_redis()
    await redis.set("task_lock:test.overlap", "someone-else", ex=60)
    calls: list[int] = []

    async def job() -> int:
        calls.append(1)
        return 1

    await run_tracked("test.overlap", job)
    assert calls == []
    await redis.delete("task_lock:test.overlap")
    await run_tracked("test.overlap", job)

    statuses = sorted(run.status for run in await runs("test.overlap"))
    assert statuses == ["SKIPPED", "SUCCESS"]
    assert await redis.get("task_lock:test.overlap") is None


@tracked_task("test.celery_wrapper")
async def _wrapped(x: int) -> int:
    return x * 2


def test_celery_task_runs_on_the_process_loop_and_records_the_trigger() -> None:
    # Celery calls tasks from sync code; run_async drives them on the process's own loop.
    assert _wrapped.apply(args=(21,), kwargs={"_trigger": "EVENT"}).get() == 42
    assert _wrapped.apply(args=(1,)).get() == 2

    triggers = sorted(run.trigger for run in run_async(runs("test.celery_wrapper")))
    assert triggers == ["EVENT", "MANUAL"]


async def test_prune_deletes_rows_older_than_the_retention() -> None:
    old = datetime.now(UTC) - timedelta(days=31)
    async with AsyncSessionLocal() as db:
        db.add(TaskRun(task_name="test.old", trigger="BEAT", status="SUCCESS", started_at=old))
        db.add(TaskRun(task_name="test.recent", trigger="BEAT", status="SUCCESS"))
        await db.commit()

    result = await prune_task_runs.run_async_fn()

    assert result["retention_days"] == 30 and result["deleted"] >= 1
    assert await runs("test.old") == []
    assert len(await runs("test.recent")) == 1
