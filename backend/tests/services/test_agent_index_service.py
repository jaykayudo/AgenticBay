"""agent_embeddings stays in step with agents.status (GAP-AGT-01, GAP-SRCH-01)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import AgentStatus
from app.services.agent_index_service import AgentIndexService, AgentVectorIndexError
from app.tasks.agent_health_tasks import _suspend_agent
from tests.conftest import make_agent, make_user

# The production table is created by raw SQL in migration 0001 (pgvector); this is
# the same shape with SQLite types.
_CREATE_TABLE = text(
    """
    CREATE TABLE agent_embeddings (
        agent_id TEXT PRIMARY KEY, name TEXT, description TEXT, category TEXT,
        tags TEXT, rating REAL, pricing TEXT, status TEXT NOT NULL DEFAULT 'ACTIVE',
        embedding TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """
)


class FakeVectorSearch:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.texts: list[str] = []

    async def embed_document(self, text_: str) -> list[float]:
        if self.fail:
            raise RuntimeError("voyage down")
        self.texts.append(text_)
        return [0.1, 0.2]


@pytest.fixture
async def db(db_session: AsyncSession) -> AsyncSession:
    await db_session.execute(_CREATE_TABLE)
    return db_session


def index_service(db: AsyncSession, vectors: FakeVectorSearch | None = None) -> AgentIndexService:
    return AgentIndexService(db, vector_search=vectors or FakeVectorSearch())  # type: ignore[arg-type]


async def indexed_status(db: AsyncSession, agent_id: object) -> str | None:
    result = await db.execute(
        text("SELECT status FROM agent_embeddings WHERE agent_id = :id"), {"id": str(agent_id)}
    )
    return result.scalar_one_or_none()


async def test_index_writes_the_real_status_not_active(db: AsyncSession) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id, status=AgentStatus.DRAFT, name="Summ")
    vectors = FakeVectorSearch()

    await index_service(db, vectors).index(agent)

    assert await indexed_status(db, agent.id) == "DRAFT"
    assert vectors.texts == ["Summ. A test service agent"]


async def test_reindex_updates_the_existing_row(db: AsyncSession) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id, status=AgentStatus.PENDING)
    service = index_service(db)
    await service.index(agent)

    agent.status = AgentStatus.ACTIVE
    await service.index(agent)

    assert await indexed_status(db, agent.id) == "ACTIVE"


@pytest.mark.parametrize("status", list(AgentStatus))
async def test_sync_status_copies_every_status(db: AsyncSession, status: AgentStatus) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id, status=AgentStatus.ACTIVE)
    service = index_service(db)
    await service.index(agent)

    agent.status = status
    await service.sync_status(agent)

    assert await indexed_status(db, agent.id) == status.value


async def test_remove_deletes_the_row(db: AsyncSession) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id)
    service = index_service(db)
    await service.index(agent)

    await service.remove(agent.id)

    assert await indexed_status(db, agent.id) is None


async def test_embedding_failure_raises_index_error(db: AsyncSession) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id)

    with pytest.raises(AgentVectorIndexError):
        await index_service(db, FakeVectorSearch(fail=True)).index(agent)


async def test_health_auto_suspend_hides_the_agent_from_search(db: AsyncSession) -> None:
    owner = await make_user(db)
    agent = await make_agent(db, owner.id, status=AgentStatus.ACTIVE)
    await index_service(db).index(agent)

    @asynccontextmanager
    async def session_factory():
        yield db

    with (
        patch("app.tasks.agent_health_tasks.AsyncSessionLocal", session_factory),
        patch("app.tasks.agent_health_tasks._notify_owner", AsyncMock()),
    ):
        await _suspend_agent(agent.id, agent.base_url, owner.id, 5, "timeout")

    assert agent.status == AgentStatus.SUSPENDED
    assert await indexed_status(db, agent.id) == "SUSPENDED"
