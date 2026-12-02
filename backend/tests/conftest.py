"""
Shared test configuration and fixtures.

Each test that uses `db_session` gets a fresh SQLite in-memory database —
tables are created before the test runs and the engine is disposed after,
giving true per-test isolation at essentially zero cost.
"""

import os

# Must be set before any app module is imported so pydantic-settings can
# construct the Settings object without requiring a real .env file.
os.environ["APP_ENV"] = "testing"
os.environ["NETWORK_MODE"] = "LOCAL"
os.environ["ADMIN_JWT_SECRET"] = "test-admin-jwt-secret-for-testing-only-0123456789"
os.environ["KEY_MASTER_KEY"] = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
os.environ["OUTBOX_DISPATCH_ON_COMMIT"] = "false"
os.environ["PASSWORD_BREACH_CHECK_ENABLED"] = "false"
os.environ["DEBUG"] = "true"
os.environ["SECRET_KEY"] = "test-secret-key-for-testing-only-32c"
os.environ["JWT_SECRET"] = "test-jwt-secret-for-testing-only-32c"
os.environ["DATABASE_URL"] = "postgresql+asyncpg://test:test@localhost/testdb"
os.environ["DATABASE_URL_SYNC"] = "postgresql+psycopg2://test:test@localhost/testdb"
# Never send real email from tests, whatever a local .env says.
os.environ["USE_CONSOLE_DELIVERY"] = "true"
# Aggregates are computed on every call in tests (the cache has its own tests)
os.environ["AGGREGATE_CACHE_TTL_SECONDS"] = "0"
os.environ["RESEND_API_KEY"] = ""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

# ── SQLite compatibility patches ───────────────────────────────────────────────
# SQLite's type compiler doesn't know about PostgreSQL-specific types.
# Patch it once here so `create_all` works without touching the production models.
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler  # noqa: E402


def _sqlite_visit_JSONB(self, type_, **kw) -> str:  # type: ignore[no-untyped-def]  # noqa: N802
    return "JSON"


SQLiteTypeCompiler.visit_JSONB = _sqlite_visit_JSONB  # type: ignore[attr-defined]
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.llm.usage import UsageEvent, set_usage_recorder  # noqa: E402
from app.models.agents import Agent, AgentHostingType, AgentStatus  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.models.invoices import Invoice, InvoiceStatus  # noqa: E402
from app.models.jobs import Job, JobStatus  # noqa: E402
from app.models.sessions import ConnectionType, Session, SessionPhase  # noqa: E402
from app.models.users import User, UserRole, UserStatus  # noqa: E402
from app.notifications import delivery  # noqa: E402
from app.payments.core.enums import Chain  # noqa: E402
from app.repositories.agent_repo import AgentRepository  # noqa: E402
from app.repositories.job_repo import JobRepository  # noqa: E402
from app.repositories.session_repo import SessionRepository  # noqa: E402
from app.repositories.user_repo import UserRepository  # noqa: E402

# ──────────────────────────────────────────────────────────────────────────────
# Core session fixture — fresh in-memory DB per test
# ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def no_real_notification_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests never reach the Celery broker; tests that care install a recorder."""
    monkeypatch.setattr(delivery, "enqueue_email", lambda *args, **kwargs: None)
    monkeypatch.setattr(delivery, "enqueue_push", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def llm_usage_events() -> Iterator[list[UsageEvent]]:
    """Unit tests never write `llm_usage` rows; the events land in this list instead."""
    events: list[UsageEvent] = []

    async def _record(event: UsageEvent) -> None:
        events.append(event)

    previous = set_usage_recorder(_record)
    yield events
    set_usage_recorder(previous)


@pytest.fixture
async def db_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    # Let SQLAlchemy own BEGIN so SAVEPOINTs (session.begin_nested) work as on Postgres.
    @event.listens_for(engine.sync_engine, "connect")
    def _no_driver_transactions(dbapi_connection, connection_record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def agent_embeddings(db_session: AsyncSession) -> AsyncSession:
    """The search index table (raw SQL in migration 0001), in SQLite form."""
    await db_session.execute(
        text(
            """
            CREATE TABLE agent_embeddings (
                agent_id TEXT PRIMARY KEY, name TEXT, description TEXT, category TEXT,
                tags TEXT, rating REAL, pricing TEXT, status TEXT NOT NULL DEFAULT 'ACTIVE',
                embedding TEXT, embedding_model TEXT, dimension INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    )
    return db_session


# ──────────────────────────────────────────────────────────────────────────────
# Entity factory helpers
# Call these inside tests (not as fixtures) so each test controls its own data.
# ──────────────────────────────────────────────────────────────────────────────


async def make_user(session: AsyncSession, **kwargs) -> User:
    defaults: dict = dict(
        email=f"user_{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.BUYER,
        status=UserStatus.ACTIVE,
        email_verified=False,
        kyc_verified=False,
        notification_preferences={},
    )
    defaults.update(kwargs)
    return await UserRepository(session).create(**defaults)


async def make_agent(session: AsyncSession, owner_id: uuid.UUID, **kwargs) -> Agent:
    defaults: dict = dict(
        owner_id=owner_id,
        name="Test Agent",
        slug=f"test-agent-{uuid.uuid4().hex[:8]}",
        description="A test service agent",
        hosting_type=AgentHostingType.EXTERNALLY_HOSTED,
        base_url="https://agent.example.com",
        status=AgentStatus.ACTIVE,
        categories=[],
        tags=[],
        pricing_summary={},
    )
    defaults.update(kwargs)
    return await AgentRepository(session).create(**defaults)


async def make_session(session: AsyncSession, user_id: uuid.UUID, **kwargs) -> Session:
    defaults: dict = dict(
        user_id=user_id,
        phase=SessionPhase.CONNECTED,
        connection_type=ConnectionType.WEBSOCKET,
    )
    defaults.update(kwargs)
    return await SessionRepository(session).create(**defaults)


async def make_job(
    session: AsyncSession,
    session_id: uuid.UUID,
    buyer_id: uuid.UUID,
    agent_id: uuid.UUID,
    **kwargs,
) -> Job:
    seq = kwargs.pop("seq", None)
    if seq is None:
        existing = await JobRepository(session).get_by_session(session_id)
        seq = len(existing) + 1
    defaults: dict = dict(
        session_id=session_id,
        seq=seq,
        buyer_id=buyer_id,
        agent_id=agent_id,
        status=JobStatus.CREATED,
        arguments={},
    )
    defaults.update(kwargs)
    return await JobRepository(session).create(**defaults)


async def make_invoice(
    session: AsyncSession,
    job_id: uuid.UUID,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    agent_id: uuid.UUID,
    **kwargs,
) -> Invoice:
    """An invoice row (no items or deposit target): 10 USDC on Arc, pending."""
    defaults: dict = dict(
        job_id=job_id,
        session_id=session_id,
        user_id=user_id,
        agent_id=agent_id,
        chain=Chain.ARC,
        token="USDC",
        status=InvoiceStatus.PENDING,
        total_base=Decimal(10_000_000),
        received_base=Decimal(0),
        expires_at=datetime.now(UTC) + timedelta(hours=2),
    )
    defaults.update(kwargs)
    invoice = Invoice(**defaults)
    session.add(invoice)
    await session.flush()
    return invoice
