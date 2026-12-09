"""Changing the embedding model, then reindexing, gives working search (D-28).

Real Postgres with pgvector; the embedding providers are deterministic fakes
with different dimensions, standing in for two real models.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Sequence
from typing import Any

import pytest
from sqlalchemy import delete, text

from app.agents.orchestrator.vector_search import VectorSearch
from app.core.database import AsyncSessionLocal
from app.llm.embeddings import BaseEmbeddingProvider, InputKind
from app.models.agents import Agent, AgentHostingType, AgentStatus
from app.models.payments import AgentPayoutAddress
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain, ReadinessStatus
from app.services.agent_index_service import AgentIndexService, reindex_embeddings

KEYWORDS = ["translat", "legal", "image", "audio"]


class KeywordEmbeddings(BaseEmbeddingProvider):
    """One dimension per keyword (plus a constant), cut to `size` dimensions."""

    provider_name = "fake"

    def __init__(self, model: str, size: int) -> None:
        super().__init__(model, dimension=size)
        self.size = size

    async def _embed(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        return [
            ([1.0 if k in t.lower() else 0.0 for k in KEYWORDS] + [0.1])[-self.size :]
            for t in texts
        ]


def vector_search(model: str, size: int) -> VectorSearch:
    search = VectorSearch(embeddings=KeywordEmbeddings(model, size))

    async def everyone_healthy(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return agents

    search._filter_healthy = everyone_healthy  # type: ignore[method-assign]
    return search


@pytest.fixture
async def agents() -> AsyncGenerator[dict[str, uuid.UUID], None]:
    async with AsyncSessionLocal() as db:
        user = User(
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role=UserRole.BUYER,
            status=UserStatus.ACTIVE,
        )
        db.add(user)
        await db.flush()
        created: dict[str, Agent] = {}
        for name, description in [
            ("Translator", "Translates documents"),
            ("Counsel", "Reviews legal contracts"),
        ]:
            created[name] = Agent(
                owner_id=user.id,
                name=name,
                slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}",
                description=description,
                hosting_type=AgentHostingType.EXTERNALLY_HOSTED,
                base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
                status=AgentStatus.ACTIVE,
                categories=[],
                tags=[],
                pricing_summary={},
            )
            db.add(created[name])
        await db.flush()
        for agent in created.values():
            db.add(  # searchable and connectable only with a READY payout address
                AgentPayoutAddress(
                    agent_id=agent.id,
                    chain=Chain.ARC,
                    token="USDC",
                    address="0x52908400098527886E0F7030069857D2E4169EE7",
                    readiness_status=ReadinessStatus.READY,
                )
            )
        # Indexed with the old model (3 dimensions).
        service = AgentIndexService(db, vector_search=vector_search("fake-old", 3))
        for agent in created.values():
            await service.index(agent)
        await db.commit()
        ids = {name: agent.id for name, agent in created.items()}
        user_id = user.id
    yield ids
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Agent).where(Agent.id.in_(list(ids.values()))))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


async def test_model_change_then_reindex_restores_search(agents: dict[str, uuid.UUID]) -> None:
    old, new = vector_search("fake-old", 3), vector_search("fake-new", 4)

    found = await old.search("translate my file", top_k=5)
    assert found[0]["id"] == str(agents["Translator"])

    # After the model changes, old vectors are never compared with new ones
    # (no dimension error, just no candidates) until they are re-embedded.
    query = await new.embeddings.embed_query("translate my file")
    assert await new._search_pgvector(query, 5) == []

    report = await reindex_embeddings(vector_search=new, batch_size=1)
    assert report.updated >= 2
    assert (report.model, report.dimension) == ("fake-new", 4)

    found = await new.search("legal review", top_k=5)
    assert found[0]["id"] == str(agents["Counsel"])
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            text(
                "SELECT embedding_model, dimension, vector_dims(embedding) "
                "FROM agent_embeddings WHERE agent_id = ANY(:ids)"
            ),
            {"ids": list(agents.values())},
        )
        assert set(rows.all()) == {("fake-new", 4, 4)}
