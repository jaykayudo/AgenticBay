"""Chain-layer tests on a file-backed SQLite database (LOCAL mode: simulated chains)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import platform_settings as settings_module
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers import heartbeat
from app.market_data import cache as market_cache
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.base import Base
from app.models.jobs import Job, JobStatus
from app.models.sessions import Session, SessionPhase
from app.models.users import User, UserRole, UserStatus
from app.payments import alerts, network_fees
from app.sessions import cache, relay
from tests.fakes import FakeRedis, open_payments

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    redis = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return redis

    for module in (settings_module, network_fees, heartbeat, cache, relay, market_cache, alerts):
        monkeypatch.setattr(module, "get_redis", _get_redis)

    async def _no_wake(session_id: uuid.UUID, peer: str) -> None:
        return None

    monkeypatch.setattr(relay.session_relay, "wake", _no_wake)
    return redis


@pytest.fixture
async def factory(tmp_path: Path, fake_redis: FakeRedis) -> AsyncIterator[Factory]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chain.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _no_driver_transactions(dbapi_connection, connection_record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def db(factory: Factory) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        # Simulated transfers confirm at once unless a test says otherwise.
        await platform_settings.set(session, SIM_CONFIRM_DELAY_SECONDS, 0, reason="tests")
        await open_payments(session)
        yield session


async def make_job(db: AsyncSession, *, price: str = "1", chain: str = "ARC") -> Job:
    """A buyer, an ACTIVE agent payable on `chain` with a FIXED-price action, a CREATED job."""
    buyer = User(
        email=f"b{uuid.uuid4().hex[:6]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
    )
    owner = User(
        email=f"o{uuid.uuid4().hex[:6]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
    )
    db.add_all([buyer, owner])
    await db.flush()
    agent = Agent(
        owner_id=owner.id,
        name="Payee",
        slug=f"payee-{uuid.uuid4().hex[:6]}",
        description="d",
        base_url=f"https://{uuid.uuid4().hex[:6]}.example",
        status=AgentStatus.ACTIVE,
    )
    db.add(agent)
    await db.flush()
    db.add(
        AgentAction(
            agent_id=agent.id,
            name="summarize",
            description="d",
            pricing={"model": "FIXED", "amount": price, "token": "USDC"},
            accepted_payment=[{"chain": chain, "token": "USDC"}],
        )
    )
    session = Session(
        user_id=buyer.id, agent_id=agent.id, phase=SessionPhase.IN_JOB, payment_chain=chain
    )
    db.add(session)
    await db.flush()
    job = Job(
        session_id=session.id,
        seq=1,
        buyer_id=buyer.id,
        agent_id=agent.id,
        action="summarize",
        arguments={},
        status=JobStatus.CREATED,
    )
    db.add(job)
    await db.commit()
    return job
