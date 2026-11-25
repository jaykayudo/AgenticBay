"""The outbox on real Postgres: SKIP LOCKED claiming, retries, giving up, cleanup."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models.outbox import OutboxEvent
from app.models.platform_settings import PlatformSettingHistory
from app.outbox import OutboxWriter, outbox_handler
from app.outbox.dispatcher import delete_processed, dispatch_pending, list_failed, retry_failed


@pytest.fixture(autouse=True)
async def clean_outbox() -> AsyncGenerator[None, None]:
    yield
    async with AsyncSessionLocal() as db:
        await db.execute(delete(OutboxEvent).where(OutboxEvent.event_type.like("test.%")))
        await db.execute(
            delete(PlatformSettingHistory).where(PlatformSettingHistory.key.like("test.%"))
        )
        await db.commit()


def new_type() -> str:
    return f"test.{uuid.uuid4().hex[:12]}"


async def write_events(event_type: str, count: int, delay: timedelta | None = None) -> None:
    async with AsyncSessionLocal() as db:
        for index in range(count):
            OutboxWriter.add(
                db,
                event_type,
                aggregate_type="test",
                aggregate_id=uuid.uuid4(),
                payload={"index": index},
                delay=delay,
            )
        await db.commit()


async def events(event_type: str) -> list[OutboxEvent]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == event_type))
        return list(rows)


async def make_due(event_type: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.event_type == event_type)
            .values(available_at=func.now())
        )
        await db.commit()


async def test_two_dispatchers_run_each_event_exactly_once() -> None:
    event_type = new_type()
    seen: list[int] = []

    @outbox_handler(event_type)
    async def handle(db: AsyncSession, event: OutboxEvent) -> None:
        await asyncio.sleep(0.01)
        seen.append(event.payload["index"])

    await write_events(event_type, 30)
    first, second = await asyncio.gather(dispatch_pending(), dispatch_pending())

    assert sorted(seen) == list(range(30))
    assert first.processed + second.processed == 30
    assert first.processed > 0 and second.processed > 0, "both dispatchers took work"
    rows = await events(event_type)
    assert all(row.processed_at is not None and row.attempts == 1 for row in rows)


async def test_handler_writes_commit_with_processed_at() -> None:
    event_type = new_type()

    @outbox_handler(event_type)
    async def handle(db: AsyncSession, event: OutboxEvent) -> None:
        db.add(PlatformSettingHistory(key=event_type, new_value=1))

    await write_events(event_type, 1)
    await dispatch_pending()

    async with AsyncSessionLocal() as db:
        written = await db.scalar(
            select(PlatformSettingHistory).where(PlatformSettingHistory.key == event_type)
        )
    assert written is not None


async def test_failure_rolls_back_handler_writes_and_backs_off() -> None:
    event_type = new_type()

    @outbox_handler(event_type)
    async def handle(db: AsyncSession, event: OutboxEvent) -> None:
        db.add(PlatformSettingHistory(key=event_type, new_value=1))
        await db.flush()
        raise ConnectionError("service agent socket not connected")

    await write_events(event_type, 1)
    report = await dispatch_pending(max_attempts=10)

    assert report.retrying == 1
    (row,) = await events(event_type)
    assert row.attempts == 1 and row.processed_at is None and row.failed_at is None
    assert "ConnectionError: service agent socket not connected" in (row.last_error or "")
    delay = (row.available_at - datetime.now(UTC)).total_seconds()
    assert 3 < delay <= 5
    async with AsyncSessionLocal() as db:
        leaked = await db.scalar(
            select(PlatformSettingHistory).where(PlatformSettingHistory.key == event_type)
        )
    assert leaked is None, "the handler's write was rolled back"

    assert (await dispatch_pending(max_attempts=10)).handled == 0, "not due yet"
    await make_due(event_type)
    await dispatch_pending(max_attempts=10)
    (row,) = await events(event_type)
    assert row.attempts == 2
    assert 8 < (row.available_at - datetime.now(UTC)).total_seconds() <= 10


async def test_gives_up_at_max_attempts_and_can_be_retried() -> None:
    event_type = new_type()
    calls: list[int] = []

    @outbox_handler(event_type)
    async def handle(db: AsyncSession, event: OutboxEvent) -> None:
        calls.append(1)
        if len(calls) <= 2:
            raise RuntimeError("still broken")

    await write_events(event_type, 1)
    await dispatch_pending(max_attempts=2)
    await make_due(event_type)
    report = await dispatch_pending(max_attempts=2)

    assert report.failed == 1
    (row,) = await events(event_type)
    assert row.failed_at is not None and row.attempts == 2
    await make_due(event_type)
    assert (await dispatch_pending(max_attempts=2)).handled == 0, "failed rows are not picked up"
    assert row.id in {item.id for item in await list_failed()}

    assert await retry_failed(row.id) is True
    assert (await dispatch_pending(max_attempts=2)).processed == 1
    (row,) = await events(event_type)
    assert row.processed_at is not None and row.failed_at is None and row.attempts == 1
    assert await retry_failed(row.id) is False, "only failed rows can be retried"


async def test_event_without_a_handler_waits_for_one() -> None:
    """A type no phase handles yet stays pending (no attempts, no error) until one registers."""
    event_type = new_type()
    await write_events(event_type, 1)

    report = await dispatch_pending(max_attempts=10)

    (row,) = await events(event_type)
    assert report.handled == 0
    assert (row.processed_at, row.failed_at, row.attempts, row.last_error) == (None, None, 0, None)


async def test_delayed_event_waits_until_available_at() -> None:
    event_type = new_type()

    @outbox_handler(event_type)
    async def handle(db: AsyncSession, event: OutboxEvent) -> None: ...

    await write_events(event_type, 1, delay=timedelta(hours=23))

    assert (await dispatch_pending()).handled == 0
    (row,) = await events(event_type)
    assert timedelta(hours=22) < row.available_at - row.created_at <= timedelta(hours=23)


async def test_cleanup_deletes_only_old_processed_rows() -> None:
    event_type = new_type()
    await write_events(event_type, 3)
    rows = await events(event_type)
    old, recent, failed = (row.id for row in rows)
    async with AsyncSessionLocal() as db:
        now = datetime.now(UTC)
        await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == old)
            .values(processed_at=now - timedelta(days=31))
        )
        await db.execute(
            update(OutboxEvent).where(OutboxEvent.id == recent).values(processed_at=now)
        )
        await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == failed)
            .values(failed_at=now - timedelta(days=90))
        )
        await db.commit()

    assert await delete_processed() >= 1

    remaining = {row.id for row in await events(event_type)}
    assert remaining == {recent, failed}


async def test_pending_index_is_partial() -> None:
    async with AsyncSessionLocal() as db:
        definition = await db.scalar(
            select(func.pg_get_indexdef(func.to_regclass("ix_outbox_events_pending")))
        )
    assert "WHERE ((processed_at IS NULL) AND (failed_at IS NULL))" in (definition or "")
