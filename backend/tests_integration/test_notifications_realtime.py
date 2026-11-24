"""Notifications across web instances (GAP-SYS-01) and end to end through the outbox."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.models.notifications import Notification
from app.models.outbox import OutboxEvent
from app.models.users import User, UserRole, UserStatus
from app.notifications import delivery, inapp, presence
from app.notifications.realtime import NotificationHub
from app.notifications.sender import NotificationSender
from app.outbox.dispatcher import dispatch_pending


class FakeSocket:
    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.received.append(payload)


async def wait_for(socket: FakeSocket, count: int = 1, timeout: float = 3.0) -> None:
    async def poll() -> None:
        while len(socket.received) < count:
            await asyncio.sleep(0.02)

    await asyncio.wait_for(poll(), timeout)


@pytest.fixture
async def hubs() -> AsyncGenerator[tuple[NotificationHub, NotificationHub], None]:
    instance_a, instance_b = NotificationHub(), NotificationHub()
    yield instance_a, instance_b
    await instance_a.close()
    await instance_b.close()


async def test_publish_on_one_instance_reaches_a_socket_on_another(
    hubs: tuple[NotificationHub, NotificationHub],
) -> None:
    instance_a, instance_b = hubs
    user_id, other_user = uuid.uuid4(), uuid.uuid4()
    socket_a, socket_b = FakeSocket(), FakeSocket()
    await instance_a.connect(user_id, socket_a)  # type: ignore[arg-type]
    await instance_b.connect(other_user, socket_b)  # type: ignore[arg-type]

    listeners = await inapp.publish(user_id, {"title": "hello"})

    await wait_for(socket_a)
    assert listeners == 2, "both instances are subscribed"
    assert socket_a.received == [{"title": "hello"}]
    assert socket_b.received == []
    assert await presence.is_online(user_id)


@pytest.fixture
async def user() -> AsyncGenerator[User, None]:
    async with AsyncSessionLocal() as db:
        account = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.AGENT_OWNER,
            status=UserStatus.ACTIVE,
            email_verified=True,
        )
        db.add(account)
        await db.commit()
    yield account
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Notification).where(Notification.user_id == account.id))
        await db.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_id == account.id))
        await db.execute(delete(User).where(User.id == account.id))
        await db.commit()


async def test_outbox_to_socket_and_email(
    user: User,
    hubs: tuple[NotificationHub, NotificationHub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emails: list[tuple[str, str]] = []
    monkeypatch.setattr(
        delivery, "enqueue_email", lambda event, to, data: emails.append((event, to))
    )
    socket = FakeSocket()
    await hubs[0].connect(user.id, socket)  # type: ignore[arg-type]

    async with AsyncSessionLocal() as db:
        NotificationSender(db).agent_listing_reviewed(
            user.id, agent_id=uuid.uuid4(), agent_name="Summarizer", approved=True
        )
        await db.commit()
    report = await dispatch_pending()

    async with AsyncSessionLocal() as db:
        errors = [e.last_error for e in (await db.scalars(select(OutboxEvent))).all()]
    assert report.processed >= 1, errors
    await wait_for(socket)
    assert socket.received[0]["title"] == "Summarizer was approved"
    assert socket.received[0]["type"] == "AGENT_LISTING_REVIEWED"
    assert emails == [("agent_listing_reviewed", user.email)]
    async with AsyncSessionLocal() as db:
        stored = await db.get(Notification, uuid.UUID(socket.received[0]["id"]))
    assert stored is not None and stored.user_id == user.id
