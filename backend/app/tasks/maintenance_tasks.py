"""Housekeeping tasks for the platform tables."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.core.platform_settings import TASK_RUNS_RETENTION_DAYS, platform_settings
from app.models.task_runs import TaskRun
from app.tasks.tracking import tracked_task


@tracked_task("task_runs.prune")
async def prune_task_runs() -> dict[str, int]:
    """Delete task_runs rows older than `task_runs.retention_days`."""
    async with AsyncSessionLocal() as db:
        days = await platform_settings.get(db, TASK_RUNS_RETENTION_DAYS)
        cutoff = datetime.now(UTC) - timedelta(days=days)
        result = await db.execute(delete(TaskRun).where(TaskRun.started_at < cutoff))
        await db.commit()
    return {"deleted": int(getattr(result, "rowcount", 0) or 0), "retention_days": days}
