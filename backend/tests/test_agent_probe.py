"""AgentProbeClient against a fake agent, and the probe path of /ws/service (C4)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.agents.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify
from app.auth import ws_tokens
from app.auth.ws_tokens import PROBE_SUBJECT, consume_service_ws_token, create_service_ws_token
from app.services import agent_probe
from app.services.agent_probe import (
    AgentProbeClient,
    is_probe_session,
    record_probe_dial_back,
    register_probe_session,
)
from app.websocket.orchestrator import router as ws_router
from tests.fakes import FakeRedis

KEY = "orch-key-123"


def ws_app() -> FastAPI:
    """Only the socket routes (the full app's startup checks need a database)."""
    application = FastAPI()
    application.include_router(ws_router)
    return application


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return fake

    monkeypatch.setattr(agent_probe, "get_redis", _get_redis)
    monkeypatch.setattr(ws_tokens, "get_redis", _get_redis)
    return fake


def fake_agent(*, dial_back: bool = True, connect_status: int = 200) -> httpx.MockTransport:
    """An agent that, like the examples, requires X-Orchestrator-Key on /capabilities and /connect."""
    connect_bodies: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        keyed = request.headers.get("X-Orchestrator-Key") == KEY
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "ready": True, "version": "1.0"})
        if request.url.path == "/capabilities":
            if not keyed:
                return httpx.Response(401, json={"detail": "Invalid orchestrator key"})
            return httpx.Response(200, json={"message": "I summarise documents."})
        if request.url.path == "/connect":
            signed = verify(
                KEY,
                request.content,
                request.headers.get(TIMESTAMP_HEADER),
                request.headers.get(SIGNATURE_HEADER),
            )
            if not keyed or not signed:
                return httpx.Response(401)
            body = json.loads(request.content)
            connect_bodies.append(body)
            if connect_status == 200 and dial_back:
                # What a real agent does: open ws_url; the socket route consumes the token.
                assert body["ws_url"].endswith(
                    f"/ws/service/{body['session_id']}?token={body['token']}"
                )
                await consume_service_ws_token(body["token"], body["session_id"])
                await record_probe_dial_back(body["session_id"])
            return httpx.Response(connect_status, json={"status": "connected"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    transport.connect_bodies = connect_bodies  # type: ignore[attr-defined]
    return transport


def probe_for(transport: httpx.MockTransport, *, key: str | None = KEY) -> AgentProbeClient:
    return AgentProbeClient(
        "http://agent.local/",
        orchestrator_key=key,
        dial_back_timeout_seconds=0.5,
        http_client=httpx.AsyncClient(transport=transport),
    )


async def test_health_is_checked_through_the_shared_client() -> None:
    async with probe_for(fake_agent()) as probe:
        health = await probe.check_health()
    assert health.healthy and health.ready
    assert health.agent_version == "1.0"


async def test_capabilities_send_the_orchestrator_key() -> None:
    async with probe_for(fake_agent()) as probe:
        result = await probe.fetch_capabilities()
    assert result.ok
    assert result.capabilities == {"message": "I summarise documents."}


async def test_capabilities_without_the_key_explain_the_fix() -> None:
    async with probe_for(fake_agent(), key=None) as probe:
        result = await probe.fetch_capabilities()
    assert not result.ok
    assert result.status_code == 401
    assert "ORCHESTRATOR_API_KEY" in (result.reason or "")


async def test_connect_succeeds_when_the_agent_dials_back(redis: FakeRedis) -> None:
    transport = fake_agent()
    async with probe_for(transport) as probe:
        result = await probe.check_connect()

    assert result.ok and result.accepted and result.dialed_back
    body = transport.connect_bodies[0]  # type: ignore[attr-defined]
    assert body["probe"] is True
    assert is_probe_session(body["session_id"])
    assert redis.values == {}, "probe keys are cleaned up"


async def test_connect_fails_without_dial_back(redis: FakeRedis) -> None:
    async with probe_for(fake_agent(dial_back=False)) as probe:
        result = await probe.check_connect()

    assert not result.ok
    assert result.accepted and not result.dialed_back
    assert "did not open" in (result.reason or "")


async def test_connect_fails_on_http_error(redis: FakeRedis) -> None:
    async with probe_for(fake_agent(connect_status=500)) as probe:
        result = await probe.check_connect()
    assert not result.ok and not result.accepted


async def test_dial_back_is_recorded_only_for_a_live_probe(redis: FakeRedis) -> None:
    await register_probe_session("probe-abc")
    assert await record_probe_dial_back("probe-unknown") is False
    assert await record_probe_dial_back("probe-abc") is True


async def test_connect_body_carries_no_key(redis: FakeRedis) -> None:
    transport = fake_agent()
    async with probe_for(transport) as probe:
        await probe.check_connect()
    body = transport.connect_bodies[0]  # type: ignore[attr-defined]
    assert "orchestrator_key" not in body
    assert KEY not in json.dumps(body)


# ── /ws/service probe path ────────────────────────────────────────────────────


def _probe_token(session_id: str) -> str:
    return asyncio.run(create_service_ws_token(agent_id=PROBE_SUBJECT, session_id=session_id))


def test_service_ws_accepts_and_closes_a_probe_dial_back(redis: FakeRedis) -> None:
    session_id = "probe-ws-1"
    redis.values[f"agent_probe:{session_id}"] = "1"
    token = _probe_token(session_id)

    client = TestClient(ws_app())
    with client.websocket_connect(f"/ws/service/{session_id}?token={token}") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1000
    assert redis.values[f"agent_probe_dialed:{session_id}"] == "1"


def test_service_ws_rejects_a_reused_probe_token(redis: FakeRedis) -> None:
    session_id = "probe-ws-2"
    redis.values[f"agent_probe:{session_id}"] = "1"
    token = _probe_token(session_id)
    client = TestClient(ws_app())
    with client.websocket_connect(f"/ws/service/{session_id}?token={token}") as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(f"/ws/service/{session_id}?token={token}"):
            pass
    assert closed.value.code == 4001


def test_service_ws_rejects_a_probe_that_is_not_live(redis: FakeRedis) -> None:
    session_id = "probe-ws-3"
    token = _probe_token(session_id)

    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(ws_app()).websocket_connect(f"/ws/service/{session_id}?token={token}"):
            pass
    assert closed.value.code == 4003
