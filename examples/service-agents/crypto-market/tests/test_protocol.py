"""The Agentic Bay protocol (Phase 5): signed /connect, CANCEL, FAILED, replays, disputes."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src import main, orchestrator_ws
from src.agentic_protocol import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign, verify_connect
from src.config import settings
from src.session_manager import SessionManager

KEY = settings.ORCHESTRATOR_API_KEY


def connect_body() -> bytes:
    return json.dumps(
        {
            "session_id": "s-1",
            "token": "t",
            "orchestrator_ws_url": "ws://orchestrator",
            "ws_url": "ws://orchestrator/ws/service/s-1?token=t",
            "reconnect_url": "http://orchestrator/api/agent-sessions/s-1/token",
            "agent_id": "a-1",
        }
    ).encode()


def headers_for(body: bytes, key: str = KEY) -> dict[str, str]:
    ts = int(time.time())
    return {
        "X-Orchestrator-Key": KEY,
        "Content-Type": "application/json",
        TIMESTAMP_HEADER: str(ts),
        SIGNATURE_HEADER: sign(key, ts, body),
    }


@pytest.fixture
def no_dial_back(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    clients: list[Any] = []

    async def run(self: Any) -> None:
        clients.append(self)

    monkeypatch.setattr(orchestrator_ws.OrchestratorWSClient, "run", run)
    return clients


def test_connect_requires_the_orchestrators_signature(no_dial_back: list[Any]) -> None:
    client = TestClient(main.app)
    body = connect_body()

    assert client.post("/connect", content=body, headers=headers_for(body, "wrong")).status_code == 401
    ok = client.post("/connect", content=body, headers=headers_for(body))

    assert ok.status_code == 200
    (ws_client,) = no_dial_back
    assert ws_client.ws_url == "ws://orchestrator/ws/service/s-1?token=t"
    assert ws_client.agent_id == "a-1"


def test_verify_connect_refuses_tampered_bodies() -> None:
    body = connect_body()
    headers = headers_for(body)
    assert verify_connect(KEY, body, headers)
    assert not verify_connect(KEY, body + b" ", headers)
    assert not verify_connect(KEY, body, {})


class Socket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


def socket_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> tuple[Any, Socket]:
    monkeypatch.setattr(orchestrator_ws, "handle_command", handler)
    manager = SessionManager()
    manager.create("s-1")
    client = orchestrator_ws.OrchestratorWSClient("s-1", "ws://x", manager)
    socket = Socket()
    client.ws, client._running = socket, True
    return client, socket


@pytest.mark.asyncio
async def test_cancel_stops_the_work_and_is_acknowledged(monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.Event()

    async def slow(**kw: Any) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(60)
        return {"type": "JOB_DONE", "data": {"message": "late"}}

    client, socket = socket_client(monkeypatch, slow)
    await client._handle_message(json.dumps({"command": "work", "arguments": {}, "job_id": "j1", "seq": 1}))
    await started.wait()
    await client._handle_message(json.dumps({"type": "CANCEL", "data": {"job_id": "j1"}, "seq": 2}))
    await asyncio.sleep(0)

    assert client._work.cancelled()
    assert socket.sent == [{"type": "CANCEL_ACK", "data": {"job_id": "j1"}}]


@pytest.mark.asyncio
async def test_errors_are_reported_as_failed_with_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(**kw: Any) -> dict[str, Any]:
        raise RuntimeError("upstream down")

    client, socket = socket_client(monkeypatch, broken)
    await client._handle_message(json.dumps({"command": "work", "arguments": {}, "job_id": "j2", "seq": 1}))
    await client._work

    (reply,) = socket.sent
    assert reply["type"] == "FAILED" and reply["data"]["job_id"] == "j2"
    assert "upstream down" in reply["data"]["reason"]


@pytest.mark.asyncio
async def test_results_carry_the_job_and_replays_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def done(**kw: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"type": "JOB_DONE", "data": {"message": "ok", "details": {}}}

    client, socket = socket_client(monkeypatch, done)
    command = json.dumps({"command": "work", "arguments": {}, "job_id": "j3", "seq": 5})
    await client._handle_message(command)
    await client._work
    await client._handle_message(command)  # replayed after a reconnect

    assert calls == 1
    assert socket.sent == [{"type": "JOB_DONE", "data": {"message": "ok", "details": {}, "job_id": "j3"}}]


@pytest.mark.asyncio
async def test_disputes_get_one_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    client, socket = socket_client(monkeypatch, None)
    await client._handle_message(
        json.dumps({"type": "DISPUTE_OPENED", "data": {"job_id": "j", "dispute_id": "d1"}, "seq": 1})
    )

    (reply,) = socket.sent
    assert reply["type"] == "DISPUTE_RESPONSE" and reply["data"]["dispute_id"] == "d1"


@pytest.mark.asyncio
async def test_payment_confirmed_starts_the_paid_work(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    async def run(**kw: Any) -> dict[str, Any]:
        seen.append((kw["command"], kw["arguments"]))
        return {"type": "JOB_DONE", "data": {"message": "ok", "details": {}}}

    client, socket = socket_client(monkeypatch, run)
    notice = {"type": "PAYMENT_CONFIRMED", "data": {"invoice_id": "inv-1", "job_id": "j9"}, "seq": 1}
    await client._handle_message(json.dumps(notice))
    await client._work

    assert seen == [("payment_confirmed", {"invoice_id": "inv-1", "job_id": "j9"})]
    assert socket.sent == [{"type": "JOB_DONE", "data": {"message": "ok", "details": {}, "job_id": "j9"}}]


def test_payment_v2_has_no_payout_address() -> None:
    from src.agentic_protocol import payment

    message = payment("2.50", "Summary")
    assert message == {
        "type": "PAYMENT",
        "data": {
            "items": [{"kind": "SERVICE_FEE", "amount": "2.50", "token": "USDC"}],
            "description": "Summary",
        },
    }
