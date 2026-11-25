"""Chain-layer tests on a file-backed SQLite database (LOCAL mode: simulated chains)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import platform_settings as settings_module
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.models.base import Base
from tests.fakes import FakeRedis

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    redis = FakeRedis()

    async def _get_redis() -> FakeRedis:
        return redis

    monkeypatch.setattr(settings_module, "get_redis", _get_redis)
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
        yield session
