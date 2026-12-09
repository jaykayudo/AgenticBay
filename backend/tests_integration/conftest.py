"""Integration suite on real Postgres and Redis (D-57, GAP-OPS-01).

Run explicitly: `uv run pytest tests_integration` (or `make test-integration`).
Plain `uv run pytest` never collects this folder (testpaths = ["tests"]).

Safety: TEST_DATABASE_URL must name a database ending in `_test` that is not
the configured DATABASE_URL, and TEST_REDIS_URL must be set. The suite migrates
that database to head and flushes that Redis DB index between tests.
"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _refuse(reason: str) -> None:
    pytest.exit(f"tests_integration refused to run: {reason}", returncode=4)


def _configure_environment() -> None:
    test_db = os.environ.get("TEST_DATABASE_URL", "")
    test_redis = os.environ.get("TEST_REDIS_URL", "")
    if not test_db or not test_redis:
        _refuse("set TEST_DATABASE_URL and TEST_REDIS_URL (see `make test-integration`)")
    db_name = urlsplit(test_db).path.lstrip("/")
    if not db_name.endswith("_test"):
        _refuse(f"the test database name must end in '_test' (got {db_name!r})")
    configured = os.environ.get("DATABASE_URL") or dotenv_values(BACKEND_DIR / ".env").get(
        "DATABASE_URL"
    )
    if (
        configured
        and urlsplit(configured).path == urlsplit(test_db).path
        and (urlsplit(configured).hostname == urlsplit(test_db).hostname)
    ):
        _refuse("TEST_DATABASE_URL points at the configured DATABASE_URL")

    os.environ.update(
        {
            "APP_ENV": "testing",  # NullPool: every session opens its own connection
            "DEBUG": "false",
            "NETWORK_MODE": "LOCAL",  # the test database is a LOCAL-mode database
            "DATABASE_URL": test_db,
            "DATABASE_URL_SYNC": test_db.replace("+asyncpg", "+psycopg2"),
            "REDIS_URL": test_redis,
            "USE_CONSOLE_DELIVERY": "true",
            "RESEND_API_KEY": "",
            "PASSWORD_BREACH_CHECK_ENABLED": "false",
            "OUTBOX_DISPATCH_ON_COMMIT": "false",  # tests call the dispatcher directly
        }
    )
    os.environ.setdefault("SECRET_KEY", "integration-secret-key-not-for-production")
    os.environ.setdefault("JWT_SECRET", "integration-jwt-secret-not-for-production")
    os.environ.setdefault("ADMIN_JWT_SECRET", "integration-admin-jwt-secret-not-for-production-0")
    os.environ.setdefault("KEY_MASTER_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")


_configure_environment()
sys.path.insert(0, str(BACKEND_DIR))

import redis  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import settings  # noqa: E402


def alembic_config() -> Config:
    """Alembic config for the test database (env.py reads the URL from settings)."""
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return config


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    """Bring the test database to head once per run."""
    command.upgrade(alembic_config(), "head")


@pytest.fixture(autouse=True)
def clean_redis() -> Iterator[None]:
    """Flush the test Redis DB index before each test."""
    client = redis.Redis.from_url(settings.REDIS_URL)
    client.flushdb()
    yield
    client.close()


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    """A session whose work is rolled back after the test, even if the code under test commits."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    async with engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await outer.rollback()
    await engine.dispose()


async def open_payments() -> None:
    """A zero network fee on every enabled chain, committed (replacing any): without one,
    invoices are refused and chains aren't offered to buyers. Tests that need another
    fee set it on top."""
    from sqlalchemy import delete  # noqa: PLC0415

    from app.core.database import AsyncSessionLocal  # noqa: PLC0415
    from app.models.network_fees import NetworkFee, NetworkFeeHistory  # noqa: PLC0415
    from app.payments.network_fees import set_network_fee  # noqa: PLC0415
    from app.payments.registry import enabled_chains  # noqa: PLC0415

    async with AsyncSessionLocal() as db:
        await db.execute(delete(NetworkFeeHistory))
        await db.execute(delete(NetworkFee))
        for chain in enabled_chains():
            await set_network_fee(
                db, chain=chain, token="USDC", amount_base=0, by=None, reason="tests"
            )
        await db.commit()


@pytest.fixture(autouse=True)
async def payments_open() -> AsyncGenerator[None, None]:
    """Every test starts with payments open (see `open_payments`)."""
    await open_payments()
    yield
