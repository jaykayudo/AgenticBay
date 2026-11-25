"""Fixtures for the session and job layer (Phase 5) on a file-backed SQLite database.

The orchestrator, services and timers open their own sessions, so the database
must outlive one connection (a temp file, not :memory:). Redis is a fake; relay
wake-ups are recorded instead of published. Messages "sent" to a peer are rows in
`session_messages`, read back with `sent()`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agents.orchestrator.agent import OrchestratorAgent
from app.agents.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify
from app.auth import ws_tokens
from app.core import platform_settings as settings_module
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.base import Base
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.outbox import OutboxEvent
from app.models.payments import AgentPayoutAddress
from app.models.sessions import MessageDirection, Session, SessionMessage, SessionPhase
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.core.types import DepositTarget, PaymentRequest
from app.services.health_client import HealthCheckResult
from app.services.invoice_service import CreatedInvoice
from app.sessions import cache, relay
from tests.fakes import FakeRedis

AGENT_KEY = "agent-key-for-tests"


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    redis = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return redis

    for module in (settings_module, cache, relay, ws_tokens):
        monkeypatch.setattr(module, "get_redis", _get_redis)
    return redis


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every relay wake-up (session id, peer), instead of Redis pub/sub."""
    seen: list[tuple[str, str]] = []

    async def _wake(session_id: uuid.UUID, peer: str) -> None:
        seen.append((str(session_id), peer))

    monkeypatch.setattr(relay.session_relay, "wake", _wake)
    return seen


@pytest.fixture
async def factory(
    tmp_path: Path, fake_redis: FakeRedis, wakes: list[tuple[str, str]]
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _no_driver_transactions(dbapi_connection, connection_record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "CREATE TABLE agent_embeddings (agent_id TEXT PRIMARY KEY, name TEXT, "
                "description TEXT, category TEXT, tags TEXT, rating REAL, pricing TEXT, "
                "status TEXT, embedding TEXT, embedding_model TEXT, dimension INTEGER, "
                "created_at TIMESTAMP, updated_at TIMESTAMP)"
            )
        )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


# ── Data ──────────────────────────────────────────────────────────────────────


async def add(factory: async_sessionmaker[AsyncSession], *rows: Any) -> None:
    async with factory() as db:
        db.add_all(rows)
        await db.commit()


def user(**kw: Any) -> User:
    return User(
        email=kw.pop("email", f"u{uuid.uuid4().hex[:8]}@example.com"),
        role=UserRole.BUYER,
        status=UserStatus.ACTIVE,
        email_verified=True,
        kyc_verified=False,
        notification_preferences={},
        **kw,
    )


def agent(owner: User, key: str | None = None, **kw: Any) -> Agent:
    a = Agent(
        owner_id=owner.id,
        name=kw.pop("name", "Doc Summarizer"),
        slug=f"agent-{uuid.uuid4().hex[:8]}",
        description="Summarizes documents",
        base_url="https://agent.example.com",
        status=kw.pop("status", AgentStatus.ACTIVE),
        categories=[],
        tags=[],
        pricing_summary={},
        **kw,
    )
    a.orchestrator_api_key = key or f"key-{uuid.uuid4().hex}"
    return a


PAYOUT_ADDRESS = "0x52908400098527886E0F7030069857D2E4169EE7"


def payout(a: Agent, chain: Chain = Chain.ARC, ready: bool = True) -> AgentPayoutAddress:
    """An active payout address (READY unless told otherwise)."""
    return AgentPayoutAddress(
        agent_id=a.id,
        chain=chain,
        token="USDC",
        address=PAYOUT_ADDRESS,
        readiness_status=ReadinessStatus.READY if ready else ReadinessStatus.NOT_READY,
    )


def action(a: Agent, name: str = "summarize", **kw: Any) -> AgentAction:
    return AgentAction(
        agent_id=a.id,
        name=name,
        description=f"{name} things",
        input_schema=kw.pop(
            "input_schema",
            {
                "type": "object",
                "properties": {"document": {"type": "string"}},
                "required": ["document"],
            },
        ),
        output_schema={},
        is_active=True,
        **kw,
    )


@pytest.fixture
async def world(factory: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """A buyer, an agent owner, an ACTIVE agent with one action."""
    buyer, owner = user(), user()
    await add(factory, buyer, owner)
    a = agent(owner, key=AGENT_KEY)
    await add(factory, a)
    await add(factory, action(a, max_duration_minutes=30), payout(a))
    return {"buyer": buyer, "owner": owner, "agent": a}


async def make_session(
    factory: async_sessionmaker[AsyncSession],
    owner: User,
    phase: SessionPhase = SessionPhase.STARTED,
    agent_id: uuid.UUID | None = None,
    **kw: Any,
) -> Session:
    s = Session(user_id=owner.id, phase=phase, agent_id=agent_id, **kw)
    await add(factory, s)
    return s


async def make_job(
    factory: async_sessionmaker[AsyncSession],
    session: Session,
    status: JobStatus,
    *,
    seq: int = 1,
    **kw: Any,
) -> Job:
    assert session.agent_id is not None
    j = Job(
        session_id=session.id,
        seq=seq,
        buyer_id=session.user_id,
        agent_id=session.agent_id,
        action=kw.pop("action", "summarize"),
        arguments=kw.pop("arguments", {"document": "hi"}),
        status=status,
        **kw,
    )
    await add(factory, j)
    async with factory() as db:
        row = await db.get(Session, session.id)
        assert row is not None
        row.job_count = max(row.job_count, seq)
        await db.commit()
    return j


async def make_invoice(
    factory: async_sessionmaker[AsyncSession], job: Job, *, expires_in_minutes: int = 30
) -> Invoice:
    invoice = Invoice(
        session_id=job.session_id,
        job_id=job.id,
        payer_user_id=job.buyer_id,
        service_agent_id=job.agent_id,
        amount=Decimal("0.5"),
        marketplace_fee=Decimal("0.025"),
        agent_payout=Decimal("0.475"),
        description="Summarization",
        payee_wallet_address="0xPAYEE",
        marketplace_wallet_address="0xMARKET",
        status=InvoiceStatus.PENDING,
        expires_at=datetime.now(UTC) + timedelta(minutes=expires_in_minutes),
    )
    await add(factory, invoice)
    return invoice


# ── Reading back ──────────────────────────────────────────────────────────────


async def sent(
    factory: async_sessionmaker[AsyncSession], session_id: uuid.UUID, direction: MessageDirection
) -> list[dict[str, Any]]:
    """Payloads logged for one direction, in seq order."""
    async with factory() as db:
        rows = await db.scalars(
            select(SessionMessage)
            .where(SessionMessage.session_id == session_id, SessionMessage.direction == direction)
            .order_by(SessionMessage.seq)
        )
        return [dict(r.payload) for r in rows]


async def to_user(
    factory: async_sessionmaker[AsyncSession], session_id: uuid.UUID
) -> list[dict[str, Any]]:
    return await sent(factory, session_id, MessageDirection.ORC_TO_UA)


async def to_service(
    factory: async_sessionmaker[AsyncSession], session_id: uuid.UUID
) -> list[dict[str, Any]]:
    return await sent(factory, session_id, MessageDirection.ORC_TO_SA)


async def reload(factory: async_sessionmaker[AsyncSession], model: Any, row_id: uuid.UUID) -> Any:
    async with factory() as db:
        return await db.get(model, row_id)


async def outbox_types(factory: async_sessionmaker[AsyncSession]) -> list[str]:
    async with factory() as db:
        rows = await db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at))
        types = []
        for row in rows:
            if row.event_type == "notification.requested":
                types.append(f"notify:{row.payload['event']}")
            elif row.event_type == "admin.notification_requested":
                types.append(f"admin:{row.payload['event']}")
            else:
                types.append(row.event_type)
        return types


# ── The orchestrator with fakes around it ────────────────────────────────────


class FakeAgentServer:
    """An agent's HTTP side: /capabilities and a signed /connect."""

    def __init__(self, *, connect_status: int = 200, capabilities: str = "I summarize.") -> None:
        self.connect_status = connect_status
        self.capabilities = capabilities
        self.connects: list[dict[str, Any]] = []
        self.signed: list[bool] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Orchestrator-Key") != AGENT_KEY:
            return httpx.Response(401)
        if request.url.path == "/capabilities":
            return httpx.Response(200, json={"message": self.capabilities})
        if request.url.path == "/connect":
            self.signed.append(
                verify(
                    AGENT_KEY,
                    request.content,
                    request.headers.get(TIMESTAMP_HEADER),
                    request.headers.get(SIGNATURE_HEADER),
                )
            )
            self.connects.append(json.loads(request.content))
            return httpx.Response(self.connect_status, json={"status": "connected"})
        return httpx.Response(404)


class FakeHealth:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    async def check(self, base_url: str, **kw: Any) -> HealthCheckResult:
        return HealthCheckResult(
            healthy=self.healthy,
            ready=self.healthy,
            status="ok" if self.healthy else "down",
            reason=None if self.healthy else "timeout",
            agent_version="1",
            active_sessions=0,
            response_time_ms=1.0,
        )

    async def set_cached(self, *args: Any, **kw: Any) -> None:
        return None


class FakeLLM:
    async def enrich_search_query(self, query: str) -> str:
        return query

    async def rerank_agents(
        self, original_query: str, agents: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return agents

    async def find_payment_success_command(self, capabilities: str) -> dict[str, Any]:
        return {"command": "payment_confirmed"}


class FakeSearch:
    def __init__(self, results: list[dict[str, Any]] | None = None, fail: bool = False) -> None:
        self.results = results or []
        self.fail = fail

    async def search(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("index down")
        return self.results


class FakeInvoices:
    """Invoices written to the test database; payment confirmation is scripted."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory
        self.paid = True
        self.disbursed: list[str] = []

    async def create_invoice(self, **kw: Any) -> CreatedInvoice:
        async with self.factory() as db:
            job = await db.get(Job, uuid.UUID(kw["job_id"]))
        assert job is not None
        invoice = await make_invoice(self.factory, job)
        target = DepositTarget(Chain.ARC, "0xESCROW", "", uuid.uuid4())
        request = PaymentRequest(Chain.ARC, "ethereum:usdc", "0xESCROW", "", "0.5", "USDC")
        return CreatedInvoice(invoice, target, request)

    async def confirm_payment(self, invoice_id: str) -> bool:
        return self.paid

    async def disburse_session_invoices(self, session_id: str) -> list[Any]:
        self.disbursed.append(session_id)
        raise AssertionError("CLOSE must never pay out")


@pytest.fixture
def agent_server() -> FakeAgentServer:
    return FakeAgentServer()


@pytest.fixture
def orch(
    factory: async_sessionmaker[AsyncSession], agent_server: FakeAgentServer
) -> OrchestratorAgent:
    o = OrchestratorAgent(
        session_factory=factory,
        vector_search=FakeSearch(),  # type: ignore[arg-type]
        llm=FakeLLM(),  # type: ignore[arg-type]
        health_client=FakeHealth(),  # type: ignore[arg-type]
        invoice_service=FakeInvoices(factory),  # type: ignore[arg-type]
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(agent_server.handler)),
    )
    return o
