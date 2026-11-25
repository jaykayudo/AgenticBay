"""Socket tokens (GAP-AUTH-01/03), /connect signatures, and ordered offline replay (C-9)."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.agents.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign, signed_headers, verify
from app.auth.ws_tokens import (
    WsTokenError,
    consume_service_ws_token,
    create_service_ws_token,
    create_user_ws_token,
    verify_user_ws_token,
)
from app.models.sessions import MessageDirection, SessionMessage
from app.sessions.outbound import Outbound
from app.sessions.relay import SessionRelay
from app.websocket.orchestrator import router as ws_router
from tests.fakes import FakeRedis
from tests.test_sessions.conftest import make_session, sent

Factory = async_sessionmaker[AsyncSession]

# ── Signatures ────────────────────────────────────────────────────────────────


def test_signature_round_trip_and_tampering() -> None:
    body = b'{"session_id": "s"}'
    headers = signed_headers("key", body)
    ts, sig = headers[TIMESTAMP_HEADER], headers[SIGNATURE_HEADER]

    assert verify("key", body, ts, sig)
    assert not verify("other-key", body, ts, sig)
    assert not verify("key", body + b" ", ts, sig)
    assert not verify("key", body, None, sig)
    assert not verify("key", body, "not-a-number", sig)


def test_stale_signatures_are_refused() -> None:
    body = b"{}"
    old = int(time.time()) - 600
    assert not verify("key", body, str(old), sign("key", old, body))


# ── Tokens ────────────────────────────────────────────────────────────────────


async def test_service_tokens_are_single_use(fake_redis: FakeRedis) -> None:
    session_id, agent_id = uuid.uuid4(), uuid.uuid4()
    token = await create_service_ws_token(agent_id=agent_id, session_id=session_id)

    claims = await consume_service_ws_token(token, str(session_id))
    assert (claims.agent_id, claims.session_id) == (str(agent_id), str(session_id))
    with pytest.raises(WsTokenError, match="already used"):
        await consume_service_ws_token(token, str(session_id))


async def test_tokens_only_open_their_own_socket_and_session(fake_redis: FakeRedis) -> None:
    session_id = uuid.uuid4()
    user_token = create_user_ws_token(user_id=uuid.uuid4(), session_id=session_id)
    service_token = await create_service_ws_token(agent_id=uuid.uuid4(), session_id=session_id)

    with pytest.raises(WsTokenError):
        await consume_service_ws_token(user_token, str(session_id))
    with pytest.raises(WsTokenError):
        verify_user_ws_token(service_token, str(session_id))
    with pytest.raises(WsTokenError, match="another session"):
        verify_user_ws_token(user_token, str(uuid.uuid4()))
    assert verify_user_ws_token(user_token, str(session_id)).session_id == str(session_id)


def test_a_user_token_is_refused_on_the_service_socket(fake_redis: FakeRedis) -> None:
    session_id = uuid.uuid4()
    token = create_user_ws_token(user_id=uuid.uuid4(), session_id=session_id)
    app = FastAPI()
    app.include_router(ws_router)

    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(app).websocket_connect(f"/ws/service/{session_id}?token={token}"):
            pass
    assert closed.value.code == 4001


def test_the_old_key_parameter_alone_is_refused(fake_redis: FakeRedis) -> None:
    app = FastAPI()
    app.include_router(ws_router)
    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(app).websocket_connect(f"/ws/service/{uuid.uuid4()}?key=agent-key"):
            pass
    assert closed.value.code == 4001


# ── Relay: ordered replay to a peer that was offline ──────────────────────────


@pytest.fixture
def relay(factory: Factory, monkeypatch: pytest.MonkeyPatch) -> SessionRelay:
    instance = SessionRelay(session_factory=factory)

    async def no_listener() -> None:
        return None

    monkeypatch.setattr(instance, "ensure_listening", no_listener)
    return instance


async def queue_for_service(factory: Factory, session_id: uuid.UUID, count: int) -> None:
    async with factory() as db:
        out = Outbound(db)
        for n in range(count):
            await out.to_service(session_id, {"type": "NOTICE", "data": {"n": n}})
        await db.commit()


async def test_offline_messages_are_replayed_in_order_on_attach(
    relay: SessionRelay, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])
    await queue_for_service(factory, session.id, 3)
    received: list[dict[str, Any]] = []

    async def receive(payload: dict[str, Any]) -> None:
        received.append(payload)

    await relay.attach(session.id, "service", receive)

    assert [m["data"]["n"] for m in received] == [0, 1, 2]
    assert [m["seq"] for m in received] == [1, 2, 3]
    async with factory() as db:
        rows = await db.get(SessionMessage, (await _first_id(factory, session.id)))
        assert rows is not None and rows.delivered_at is not None

    await queue_for_service(factory, session.id, 1)
    assert await relay.drain(session.id, "service") == 1
    assert received[-1]["seq"] == 4


async def test_nothing_is_lost_when_a_send_fails(
    relay: SessionRelay, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])
    await queue_for_service(factory, session.id, 3)
    calls = 0

    async def flaky(payload: dict[str, Any]) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("socket gone")

    await relay.attach(session.id, "service", flaky)
    await relay.detach(session.id, "service", flaky)

    replayed: list[int] = []

    async def receive(payload: dict[str, Any]) -> None:
        replayed.append(payload["seq"])

    await relay.attach(session.id, "service", receive)
    assert replayed == [2, 3], "the failed message and the rest come again, in order"


async def test_a_detached_peer_gets_nothing_and_its_departure_is_recorded(
    relay: SessionRelay, factory: Factory, world: dict[str, Any], fake_redis: FakeRedis
) -> None:
    session = await make_session(factory, world["buyer"])

    async def receive(payload: dict[str, Any]) -> None:
        raise AssertionError("not attached")

    await relay.attach(session.id, "service", receive)
    assert await relay.is_online(session.id, "service")
    await relay.detach(session.id, "service", receive)
    await queue_for_service(factory, session.id, 1)

    assert await relay.drain(session.id, "service") == 0
    assert not await relay.is_online(session.id, "service")
    assert (await relay.service_left_at(session.id)) is not None
    assert len(await sent(factory, session.id, MessageDirection.ORC_TO_SA)) == 1


async def test_concurrent_drains_send_each_message_once(
    relay: SessionRelay, factory: Factory, world: dict[str, Any]
) -> None:
    session = await make_session(factory, world["buyer"])
    received: list[int] = []

    async def receive(payload: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        received.append(payload["seq"])

    await relay.attach(session.id, "service", receive)
    await queue_for_service(factory, session.id, 5)
    await asyncio.gather(*(relay.drain(session.id, "service") for _ in range(4)))

    assert received == [1, 2, 3, 4, 5]


async def _first_id(factory: Factory, session_id: uuid.UUID) -> uuid.UUID:
    async with factory() as db:
        return (
            await db.scalars(
                select(SessionMessage.id)
                .where(SessionMessage.session_id == session_id)
                .order_by(SessionMessage.seq)
            )
        ).first()
