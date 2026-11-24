"""Outbox writer, after-commit hook, back-off and registry (Postgres behaviour is in tests_integration)."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.outbox import OutboxWriter, outbox_handler
from app.outbox import writer as writer_module
from app.outbox.dispatcher import backoff_seconds
from app.outbox.registry import HANDLER_MODULES, handler_for, load_handlers


def test_backoff_doubles_from_five_seconds_up_to_an_hour() -> None:
    assert [backoff_seconds(n) for n in range(1, 6)] == [5, 10, 20, 40, 80]
    assert backoff_seconds(10) == 2560
    assert backoff_seconds(11) == 3600
    assert backoff_seconds(30) == 3600


async def test_add_stages_the_event_in_the_callers_transaction(db_session: AsyncSession) -> None:
    aggregate_id = uuid.uuid4()
    OutboxWriter.add(
        db_session,
        "invoice.paid",
        aggregate_type="invoice",
        aggregate_id=aggregate_id,
        payload={"amount_paid": "2500000"},
    )
    await db_session.rollback()
    assert await db_session.scalar(select(OutboxEvent)) is None

    OutboxWriter.add(
        db_session, "invoice.paid", aggregate_type="invoice", aggregate_id=aggregate_id, payload={}
    )
    await db_session.commit()
    stored = await db_session.scalar(select(OutboxEvent))
    assert stored is not None
    assert (stored.event_type, stored.aggregate_id, stored.attempts) == (
        "invoice.paid",
        aggregate_id,
        0,
    )
    assert stored.processed_at is None and stored.failed_at is None


async def test_commit_with_events_wakes_the_dispatcher_once(db_session: AsyncSession) -> None:
    with patch.object(writer_module, "request_dispatch") as wake:
        OutboxWriter.add(
            db_session, "a.b", aggregate_type="a", aggregate_id=uuid.uuid4(), payload={}
        )
        OutboxWriter.add(
            db_session, "a.c", aggregate_type="a", aggregate_id=uuid.uuid4(), payload={}
        )
        await db_session.commit()
        await db_session.commit()  # nothing new: no second wake-up
    wake.assert_called_once_with()


async def test_rollback_does_not_wake_the_dispatcher(db_session: AsyncSession) -> None:
    with patch.object(writer_module, "request_dispatch") as wake:
        OutboxWriter.add(
            db_session, "a.b", aggregate_type="a", aggregate_id=uuid.uuid4(), payload={}
        )
        await db_session.rollback()
        await db_session.commit()
    wake.assert_not_called()


def test_request_dispatch_sends_the_task_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    send = MagicMock()
    monkeypatch.setattr(writer_module.settings, "OUTBOX_DISPATCH_ON_COMMIT", True)
    monkeypatch.setattr(writer_module.celery_app, "send_task", send)

    writer_module.request_dispatch()

    send.assert_called_once_with("outbox.dispatch", kwargs={"_trigger": "EVENT"})


def test_request_dispatch_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(writer_module.settings, "OUTBOX_DISPATCH_ON_COMMIT", True)
    monkeypatch.setattr(
        writer_module.celery_app, "send_task", MagicMock(side_effect=ConnectionError("down"))
    )
    writer_module.request_dispatch()  # the beat sweep is the safety net


def test_one_handler_per_event_type() -> None:
    event_type = f"test.{uuid.uuid4().hex}"

    @outbox_handler(event_type)
    async def first(db: AsyncSession, event: OutboxEvent) -> None: ...

    with pytest.raises(ValueError, match="already registered"):

        @outbox_handler(event_type)
        async def second(db: AsyncSession, event: OutboxEvent) -> None: ...


def test_dispatcher_loads_every_handler_module() -> None:
    load_handlers()
    assert "app.notifications.handlers" in HANDLER_MODULES
    assert handler_for("notification.requested") is not None
