"""Web Push: service, VAPID keys, handler gating and subscription routes (D-32)."""

from __future__ import annotations

import base64
import os
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.auth.jwt import create_access_token
from app.core.config import settings
from app.main import app
from app.models.push_subscriptions import PushSubscription
from app.models.users import User
from app.notifications import delivery, inapp, presence, push
from app.notifications.handlers import deliver_notification
from app.notifications.push import PushService, generate_vapid_keys
from app.notifications.sender import NotificationSender
from tests.conftest import make_user


@pytest.fixture
def vapid(monkeypatch: pytest.MonkeyPatch) -> None:
    public, private = generate_vapid_keys()
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", public)
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", private)
    monkeypatch.setattr(settings, "VAPID_SUBJECT", "mailto:ops@example.com")


def browser_keys() -> tuple[str, str]:
    """A subscription's p256dh and auth, as a browser would create them."""
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    encode = lambda raw: base64.urlsafe_b64encode(raw).decode().rstrip("=")  # noqa: E731
    return encode(public), encode(os.urandom(16))


async def subscription_for(db: AsyncSession, user: User, endpoint: str) -> PushSubscription:
    p256dh, auth = browser_keys()
    row = PushSubscription(
        user_id=user.id, endpoint=endpoint, p256dh=p256dh, auth=auth, failed_count=0
    )
    db.add(row)
    await db.flush()
    return row


# ── PushService ───────────────────────────────────────────────────────────────


async def test_real_encryption_and_vapid_signing(
    db_session: AsyncSession, vapid: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await make_user(db_session)
    await subscription_for(db_session, user, "https://push.example.com/sub/1")
    post = MagicMock(return_value=MagicMock(status_code=201, text=""))
    monkeypatch.setattr("pywebpush.requests.post", post)

    report = await PushService(db_session).send(user.id, {"title": "Hi"})

    assert (report.sent, report.removed, report.failed) == (1, 0, 0)
    headers = post.call_args.kwargs["headers"]
    assert headers["authorization"].startswith("vapid t=")
    assert headers["content-encoding"] == "aes128gcm"
    assert post.call_args.kwargs["data"], "the body is the encrypted payload"


async def test_gone_subscriptions_are_deleted_and_failures_counted(
    db_session: AsyncSession, vapid: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await make_user(db_session)
    gone = await subscription_for(db_session, user, "https://push.example.com/gone")
    broken = await subscription_for(db_session, user, "https://push.example.com/broken")

    def fake_send(subscription: PushSubscription, payload: dict[str, Any]) -> None:
        status = 410 if subscription.endpoint.endswith("gone") else 500
        raise WebPushException("push failed", response=MagicMock(status_code=status))

    monkeypatch.setattr(push, "_send_one", fake_send)
    report = await PushService(db_session).send(user.id, {"title": "Hi"})

    assert (report.removed, report.failed) == (1, 1)
    remaining = list(await db_session.scalars(select(PushSubscription)))
    assert [row.id for row in remaining] == [broken.id]
    assert remaining[0].failed_count == 1
    assert gone not in remaining


async def test_push_is_off_without_vapid_keys(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    await subscription_for(db_session, user, "https://push.example.com/sub")
    assert (await PushService(db_session).send(user.id, {})).sent == 0


# ── Handler gating ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("event", "online", "pushed"),
    [
        ("agent_health_degraded", False, True),
        ("agent_health_degraded", True, False),
        ("agent_suspended", True, True),  # high priority
        ("welcome", False, False),  # no push channel
    ],
)
async def test_push_only_when_offline_or_high_priority(
    db_session: AsyncSession,
    vapid: None,
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    online: bool,
    pushed: bool,
) -> None:
    pushes: list[dict[str, Any]] = []
    monkeypatch.setattr(delivery, "enqueue_push", lambda user_id, payload: pushes.append(payload))
    monkeypatch.setattr(delivery, "enqueue_email", lambda *args: None)

    async def fake_publish(user_id: Any, payload: Any) -> int:
        return 0

    async def fake_online(user_id: Any) -> bool:
        return online

    monkeypatch.setattr(inapp, "publish", fake_publish)
    monkeypatch.setattr(presence, "is_online", fake_online)
    user = await make_user(db_session)
    data = {
        "agent_id": "x",
        "base_url": "https://a",
        "reason": "timeout",
        "max_failures": 5,
        "failure_count": 5,
    }
    outbox_event = NotificationSender(db_session).notify(event, user.id, data)
    await db_session.flush()

    await deliver_notification(db_session, outbox_event)

    assert bool(pushes) is pushed
    if pushed:
        assert pushes[0]["notificationId"] == str(outbox_event.id) and pushes[0]["title"]


# ── Routes ────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def client_for(db_session: AsyncSession, user: User) -> httpx.AsyncClient:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    token = create_access_token(
        user_id=user.id, email=user.email, role=user.role, session_id=uuid.uuid4()
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_vapid_key_route(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    user = await make_user(db_session)
    async with client_for(db_session, user) as client:
        off = await client.get("/api/notifications/push/vapid-public-key")
        monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", "pub")
        monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "priv")
        monkeypatch.setattr(settings, "VAPID_SUBJECT", "mailto:x@example.com")
        on = await client.get("/api/notifications/push/vapid-public-key")
    assert off.status_code == 503
    assert on.json() == {"publicKey": "pub"}


async def test_subscribe_resubscribe_and_delete(db_session: AsyncSession) -> None:
    alice, bob = await make_user(db_session), await make_user(db_session)
    body = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "p", "auth": "a"}}
    async with client_for(db_session, alice) as client:
        created = await client.post("/api/notifications/push/subscriptions", json=body)
        not_https = await client.post(
            "/api/notifications/push/subscriptions", json={**body, "endpoint": "http://x"}
        )
    async with client_for(db_session, bob) as client:
        moved = await client.post("/api/notifications/push/subscriptions", json=body)
    async with client_for(db_session, alice) as client:
        foreign = await client.delete(
            f"/api/notifications/push/subscriptions/{created.json()['id']}"
        )
    async with client_for(db_session, bob) as client:
        deleted = await client.delete(
            f"/api/notifications/push/subscriptions/{created.json()['id']}"
        )

    assert created.status_code == 201 and not_https.status_code == 422
    assert moved.json()["id"] == created.json()["id"], "same endpoint, same row"
    assert foreign.status_code == 404, "the endpoint now belongs to bob"
    assert deleted.status_code == 204
    assert await db_session.scalar(select(PushSubscription)) is None
