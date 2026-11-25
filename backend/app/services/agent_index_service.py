"""The marketplace search index (`agent_embeddings`), kept in step with `agents`.

Every write goes through the caller's `AsyncSession`, so an index row changes
in the same transaction as the agent row it mirrors (GAP-AGT-01, GAP-SRCH-01).
Search only returns rows whose `status` is ACTIVE, so `sync_status` must be
called on every agent status change.

Each row records the embedding model and dimension that made its vector, and
search only compares vectors of the current model (D-28). After changing
`EMBEDDING_MODEL`, `reindex_embeddings` (CLI: `reindex-embeddings`) re-embeds
every row made with another model.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, column, or_, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator.vector_search import VectorSearch
from app.core.database import AsyncSessionLocal
from app.models.agents import Agent

logger = logging.getLogger(__name__)


class AgentVectorIndexError(Exception):
    """Raised when an agent cannot be indexed for vector search."""


_UPSERT = text(
    """
    INSERT INTO agent_embeddings (
        agent_id, name, description, category, tags, rating, pricing, status, embedding,
        embedding_model, dimension
    )
    VALUES (
        :agent_id, :name, :description, :category, CAST(:tags AS jsonb), :rating,
        CAST(:pricing AS jsonb), :status, CAST(:embedding AS vector),
        :embedding_model, :dimension
    )
    ON CONFLICT (agent_id) DO UPDATE SET
        name        = EXCLUDED.name,
        description = EXCLUDED.description,
        category    = EXCLUDED.category,
        tags        = EXCLUDED.tags,
        rating      = EXCLUDED.rating,
        pricing     = EXCLUDED.pricing,
        status      = EXCLUDED.status,
        embedding   = EXCLUDED.embedding,
        embedding_model = EXCLUDED.embedding_model,
        dimension   = EXCLUDED.dimension,
        updated_at  = CURRENT_TIMESTAMP
    """
)

_INDEX = table("agent_embeddings", column("agent_id"), column("embedding_model"))


def _stale_page(model: str, *, include_current: bool, after: Any, limit: int) -> Select[Any]:
    """Ids of rows whose vector another model made (or every row), in id order."""
    stmt = select(_INDEX.c.agent_id).order_by(_INDEX.c.agent_id).limit(limit)
    if not include_current:
        stmt = stmt.where(
            or_(_INDEX.c.embedding_model.is_(None), _INDEX.c.embedding_model != model)
        )
    if after is not None:
        stmt = stmt.where(_INDEX.c.agent_id > after)
    return stmt


_SET_EMBEDDING = text(
    """
    UPDATE agent_embeddings
    SET embedding = CAST(:embedding AS vector), embedding_model = :embedding_model,
        dimension = :dimension, updated_at = CURRENT_TIMESTAMP
    WHERE agent_id = :agent_id
    """
)

_SYNC_STATUS = text(
    "UPDATE agent_embeddings SET status = :status, updated_at = CURRENT_TIMESTAMP "
    "WHERE agent_id = :agent_id"
)

_DELETE = text("DELETE FROM agent_embeddings WHERE agent_id = :agent_id")

# Used by `python -m app.cli reindex-status`.
RESYNC_ALL_STATUSES = text(
    """
    UPDATE agent_embeddings AS ae
    SET status = a.status::text, updated_at = CURRENT_TIMESTAMP
    FROM agents AS a
    WHERE a.id = ae.agent_id AND ae.status <> a.status::text
    """
)


def document_text(agent: Agent) -> str:
    """The text embedded for an agent's search index row."""
    return f"{agent.name}. {agent.description}"


class AgentIndexService:
    """Keeps the search index row of each agent in step with the agent, in the caller's transaction."""

    def __init__(self, db: AsyncSession, *, vector_search: VectorSearch | None = None) -> None:
        self.db = db
        self.vector_search = vector_search or VectorSearch()

    async def index(self, agent: Agent) -> str:
        """Embed the agent's text and upsert its index row with its current status."""
        try:
            embedding = await self.vector_search.embed_document(document_text(agent))
        except Exception as exc:
            raise AgentVectorIndexError("Agent description could not be indexed.") from exc

        await self.db.execute(
            _UPSERT,
            {
                "agent_id": str(agent.id),
                "name": agent.name,
                "description": agent.description,
                "category": agent.categories[0] if agent.categories else "",
                "tags": json.dumps(agent.tags or []),
                "rating": float(agent.avg_rating or 0),
                "pricing": json.dumps(agent.pricing_summary or {}),
                "status": agent.status.value,
                "embedding": str(embedding),
                "embedding_model": self.vector_search.embedding_model,
                "dimension": len(embedding),
            },
        )
        return str(agent.id)

    async def sync_status(self, agent: Agent) -> None:
        """Copy the agent's status to its index row. Call on every status change."""
        await self.db.execute(
            _SYNC_STATUS, {"agent_id": str(agent.id), "status": agent.status.value}
        )

    async def remove(self, agent_id: uuid.UUID) -> None:
        """Delete the agent's index row."""
        await self.db.execute(_DELETE, {"agent_id": str(agent_id)})


@dataclass
class ReindexReport:
    """What `reindex_embeddings` did."""

    model: str
    dimension: int | None
    updated: int = 0


async def reindex_embeddings(
    *,
    include_current: bool = False,
    batch_size: int = 64,
    vector_search: VectorSearch | None = None,
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> ReindexReport:
    """Re-embed index rows made with another model than the current one.

    `include_current` re-embeds every row. Each batch commits on its own, so a
    failure keeps the batches already done and a re-run continues from there.
    """
    vectors = vector_search or VectorSearch()
    model = vectors.embedding_model
    report = ReindexReport(model=model, dimension=None)
    after: Any = None
    while True:
        async with session_factory() as db:
            page = _stale_page(
                model, include_current=include_current, after=after, limit=batch_size
            )
            ids = list(await db.scalars(page))
            if not ids:
                break
            after = ids[-1]
            agents = list(
                await db.scalars(
                    select(Agent).where(Agent.id.in_([uuid.UUID(str(i)) for i in ids]))
                )
            )
            embeddings = await vectors.embed_documents([document_text(a) for a in agents])
            for agent, embedding in zip(agents, embeddings, strict=True):
                await db.execute(
                    _SET_EMBEDDING,
                    {
                        "agent_id": str(agent.id),
                        "embedding": str(embedding),
                        "embedding_model": model,
                        "dimension": len(embedding),
                    },
                )
                report.dimension = len(embedding)
            await db.commit()
            report.updated += len(agents)
            logger.info("reindex-embeddings: %d row(s) re-embedded so far", report.updated)
    return report
