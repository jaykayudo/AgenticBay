"""Sessions and jobs end to end on real Postgres and Redis (Phase 5 acceptance).

- a session created through the API, an agent connected, two jobs run one after
  another and accepted, the session closed: every state is in Postgres, and
  flushing Redis between steps changes nothing
- a message to a service agent on another instance arrives (Redis pub/sub), and
  messages to an offline agent arrive in order when it connects
- service tokens are single use
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
import redis as sync_redis
from sqlalchemy import delete, select

from app.agents.orchestrator.agent import OrchestratorAgent
from app.api.dependencies.caller import get_caller_user
from app.auth.ws_tokens import WsTokenError, consume_service_ws_token, create_service_ws_token
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.main import app
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.jobs import Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.payments import AgentPayoutAddress
from app.models.sessions import Session, SessionPhase
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain, ReadinessStatus
from app.services.health_client import HealthCheckResult
from app.sessions.outbound import Outbound, unit_of_work
from app.sessions.relay import SessionRelay, session_relay

KEY = "integration-agent-key"
CAPABILITIES = {
    "schema_version": 2,
    "message": "I summarize.",
    "actions": [
        {
            "command": "summarize",
            "description": "d",
            "pricing": {"model": "FIXED", "amount": "0.5", "token": "USDC"},
            "accepted_payment": [{"chain": "ARC", "token": "USDC"}],
        }
    ],
}


class Health:
    async def check(self, base_url: str, **kw: Any) -> HealthCheckResult:
        return HealthCheckResult(True, True, "ok", None, "1", 0, 1.0)

    async def set_cached(self, *a: Any, **kw: Any) -> None:
        return None


def agent_http() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/capabilities":
            return httpx.Response(200, json=CAPABILITIES)
        return httpx.Response(200, json={"status": "connected"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
async def people() -> AsyncIterator[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        buyer = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.BUYER,
            status=UserStatus.ACTIVE,
        )
        owner = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.BUYER,
            status=UserStatus.ACTIVE,
        )
        db.add_all([buyer, owner])
        await db.flush()
        agent = Agent(
            owner_id=owner.id,
            name="Summarizer",
            slug=f"sum-{uuid.uuid4().hex[:8]}",
            description="Summarizes",
            base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
            status=AgentStatus.ACTIVE,
            categories=[],
            tags=[],
            pricing_summary={},
        )
        agent.orchestrator_api_key = f"{KEY}-{uuid.uuid4().hex}"
        db.add(agent)
        await db.flush()
        db.add(AgentAction(agent_id=agent.id, name="summarize", description="d", input_schema={}))
        db.add(  # searchable and connectable only with a READY payout address
            AgentPayoutAddress(
                agent_id=agent.id,
                chain=Chain.ARC,
                token="USDC",
                address="0x52908400098527886E0F7030069857D2E4169EE7",
                readiness_status=ReadinessStatus.READY,
            )
        )
        await db.commit()
        ids = {"buyer": buyer, "owner": owner, "agent": agent}
    yield ids
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Session).where(Session.user_id == ids["buyer"].id))
        await db.execute(delete(Agent).where(Agent.id == ids["agent"].id))
        await db.execute(delete(User).where(User.id.in_([ids["buyer"].id, ids["owner"].id])))
        await db.commit()
    await session_relay.close()


async def until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("timed out waiting for delivery")
        await asyncio.sleep(0.02)


def flush_redis() -> None:
    client = sync_redis.Redis.from_url(settings.REDIS_URL)
    client.flushdb()
    client.close()


async def test_two_jobs_then_close_with_redis_flushed_between_steps(people: dict[str, Any]) -> None:
    app.dependency_overrides[get_caller_user] = lambda: people["buyer"]
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            created = await http.post("/api/sessions", headers={"Authorization": "Bearer x"})
    finally:
        app.dependency_overrides.clear()
    assert created.status_code == 201
    session_id = uuid.UUID(created.json()["session_id"])

    orch = OrchestratorAgent(
        health_client=Health(),  # type: ignore[arg-type]
        http_client=agent_http(),
    )
    to_ua: list[dict[str, Any]] = []
    to_sa: list[dict[str, Any]] = []

    async def ua(payload: dict[str, Any]) -> None:
        to_ua.append(payload)

    async def sa(payload: dict[str, Any]) -> None:
        to_sa.append(payload)

    await session_relay.attach(session_id, "user", ua)
    await session_relay.attach(session_id, "service", sa)

    async def user_says(type_: str, **data: Any) -> None:
        await orch.handle_user_message(session_id, json.dumps({"type": type_, "data": data}))
        flush_redis()

    async def agent_says(type_: str, **data: Any) -> None:
        await orch.handle_service_message(session_id, json.dumps({"type": type_, "data": data}))
        flush_redis()

    await user_says("CONNECT_AGENT", agent_id=str(people["agent"].id))
    await until(lambda: any(m["type"] == "CONNECT" for m in to_ua))

    for seq in (1, 2):
        await user_says("SERVICE_AGENT", command="summarize", arguments={"document": f"doc {seq}"})
        await until(lambda: len([m for m in to_sa if m.get("command") == "summarize"]) == seq)
        job_id = to_sa[-1]["job_id"]
        await agent_says("JOB_DONE", message=f"summary {seq}", details={}, job_id=job_id)
        await until(lambda: len([m for m in to_ua if m["type"] == "JOB_DONE"]) == seq)
        await user_says("ACCEPT", job_id=job_id)
        await until(lambda: len([m for m in to_sa if m.get("type") == "JOB_ACCEPTED"]) == seq)

    await user_says("CLOSE")
    await until(lambda: to_ua[-1]["type"] == "SESSION_CLOSED")

    async with AsyncSessionLocal() as db:
        session = await db.get(Session, session_id)
        jobs = list(
            await db.scalars(select(Job).where(Job.session_id == session_id).order_by(Job.seq))
        )
        accepted = await db.scalars(
            select(OutboxEvent).where(
                OutboxEvent.event_type == "job.accepted",
                OutboxEvent.aggregate_id.in_([j.id for j in jobs]),
            )
        )
        assert session is not None and session.phase == SessionPhase.CLOSED
        assert [(j.seq, j.status) for j in jobs] == [
            (1, JobStatus.ACCEPTED),
            (2, JobStatus.ACCEPTED),
        ]
        assert len(list(accepted)) == 2
    assert [m["seq"] for m in to_ua] == sorted(m["seq"] for m in to_ua), "delivered in order"


async def test_delivery_across_instances_and_offline_replay(people: dict[str, Any]) -> None:
    async with AsyncSessionLocal() as db:
        session = Session(user_id=people["buyer"].id, phase=SessionPhase.STARTED)
        db.add(session)
        await db.commit()
        session_id = session.id

    # Offline: three messages wait in the log.
    async with unit_of_work() as (_db, out):
        for n in range(3):
            await out.to_service(session_id, {"type": "NOTICE", "data": {"n": n}})

    instance_a, instance_b = SessionRelay(), SessionRelay()
    received: list[int] = []

    async def agent_socket(payload: dict[str, Any]) -> None:
        received.append(payload["data"]["n"])

    try:
        await instance_a.attach(session_id, "service", agent_socket)
        assert received == [0, 1, 2], "replayed in order on connect"

        # Another instance writes and wakes: the holder (A) delivers via Redis pub/sub.
        await instance_b.ensure_listening()
        async with AsyncSessionLocal() as db:
            out = Outbound(db)
            await out.to_service(session_id, {"type": "NOTICE", "data": {"n": 3}})
            await db.commit()
        await instance_b.wake(session_id, "service")
        await until(lambda: received == [0, 1, 2, 3])
        assert await instance_b.is_online(session_id, "service")
    finally:
        await instance_a.close()
        await instance_b.close()


async def test_service_tokens_are_single_use_on_real_redis() -> None:
    session_id = uuid.uuid4()
    token = await create_service_ws_token(agent_id=uuid.uuid4(), session_id=session_id)

    await consume_service_ws_token(token, str(session_id))
    with pytest.raises(WsTokenError):
        await consume_service_ws_token(token, str(session_id))
