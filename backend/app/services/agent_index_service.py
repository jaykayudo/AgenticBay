"""The marketplace search index (`agent_embeddings`), kept in step with `agents`.

Every write goes through the caller's `AsyncSession`, so an index row changes
in the same transaction as the agent row it mirrors (GAP-AGT-01, GAP-SRCH-01).
Search only returns rows whose `status` is ACTIVE, so `sync_status` must be
called on every agent status change.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator.vector_search import VectorSearch
from app.models.agents import Agent


class AgentVectorIndexError(Exception):
    """Raised when an agent cannot be indexed for vector search."""


_UPSERT = text(
    """
    INSERT INTO agent_embeddings (
        agent_id, name, description, category, tags, rating, pricing, status, embedding
    )
    VALUES (
        :agent_id, :name, :description, :category, CAST(:tags AS jsonb), :rating,
        CAST(:pricing AS jsonb), :status, CAST(:embedding AS vector)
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
        updated_at  = CURRENT_TIMESTAMP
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


class AgentIndexService:
    """Keeps the search index row of each agent in step with the agent, in the caller's transaction."""

    def __init__(self, db: AsyncSession, *, vector_search: VectorSearch | None = None) -> None:
        self.db = db
        self.vector_search = vector_search or VectorSearch()

    async def index(self, agent: Agent) -> str:
        """Embed the agent's text and upsert its index row with its current status."""
        try:
            embedding = await self.vector_search.embed_document(
                f"{agent.name}. {agent.description}"
            )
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
