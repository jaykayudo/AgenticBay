from __future__ import annotations

import asyncio
import json
from typing import Any

from loguru import logger

from app.core.database import asyncpg_connection
from app.llm.embeddings import BaseEmbeddingProvider, get_embedding_provider
from app.payments.registry import enabled_chains
from app.services.health_client import AgentHealthClient

# The payout address's chain has an active USDC network fee (`network_fees.chains_with_network_fee`).
_CHAIN_HAS_NETWORK_FEE = (
    "EXISTS (SELECT 1 FROM network_fees nf WHERE nf.chain::text = p.chain::text "
    "AND nf.token = 'USDC' AND nf.is_active)"
)


class VectorSearch:
    """Embeddings (the configured `EMBEDDING_PROVIDER`) and semantic search over
    `agent_embeddings`, filtered by cached health.
    """

    def __init__(self, embeddings: BaseEmbeddingProvider | None = None) -> None:
        self._embeddings = embeddings
        self._health_client = AgentHealthClient()

    @property
    def embeddings(self) -> BaseEmbeddingProvider:
        """The embedding provider, built from settings on first use."""
        if self._embeddings is None:
            self._embeddings = get_embedding_provider()
        return self._embeddings

    # ──────────────────────────────────────────
    # PUBLIC: Main search method
    # ──────────────────────────────────────────
    async def search(
        self,
        query: str,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Embed the query, search pgvector, then filter out unhealthy agents."""
        try:
            embedding = await self._embed(query)
            # Fetch 2× top_k so we have headroom after filtering unhealthy agents
            candidates = await self._search_pgvector(embedding, top_k * 2, filters)
            healthy = await self._filter_healthy(candidates)
            return healthy[:top_k]
        except Exception as e:
            logger.error(f"Vector search failed: {e}")
            return []

    # ──────────────────────────────────────────
    # PUBLIC: Document embedding (used by AgentIndexService)
    # ──────────────────────────────────────────
    async def embed_document(self, text: str) -> list[float]:
        """Embed an agent's text for indexing."""
        return await self._embed_document(text)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed many agents' texts for indexing, batched by the provider."""
        return await self.embeddings.embed_documents(texts)

    @property
    def embedding_model(self) -> str:
        """The model current vectors are made with; search only compares these."""
        return self.embeddings.model

    # ──────────────────────────────────────────
    # PRIVATE: Health filter
    # ──────────────────────────────────────────
    async def _filter_healthy(self, agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        Remove agents that are known-unhealthy from the Redis cache.
        For agents with no cache entry (race condition), perform a live check inline.
        """

        async def is_healthy(agent: dict[str, Any]) -> bool:
            agent_id = str(agent["id"])
            cached = await self._health_client.is_healthy_from_cache(agent_id)
            if cached is not None:
                return cached
            # No cache entry — do a live check and cache the result
            try:
                result = await self._health_client.check(agent.get("base_url", ""))
                await self._health_client.set_cached(agent_id, result, 0)
                return result.healthy and result.ready
            except Exception:
                return True  # on live-check error, include the agent (fail open)

        results = await asyncio.gather(*[is_healthy(a) for a in agents])
        return [a for a, ok in zip(agents, results) if ok]

    # ──────────────────────────────────────────
    # PRIVATE: Embeddings
    # ──────────────────────────────────────────
    async def _embed(self, text: str) -> list[float]:
        """Embed a search query."""
        return await self.embeddings.embed_query(text)

    async def _embed_document(self, text: str) -> list[float]:
        """Embed a document for indexing."""
        (vector,) = await self.embeddings.embed_documents([text])
        return vector

    # ──────────────────────────────────────────
    # PRIVATE: pgvector search
    # ──────────────────────────────────────────
    async def _search_pgvector(
        self,
        embedding: list[float],
        top_k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        # $1 = embedding, $2 = top_k, $3 = embedding model, $4 = enabled chains; extra
        # filter params start at $5. Only vectors from the current model are comparable
        # (D-28), and only agents payable on an enabled chain with a network fee set are
        # listed (D-45; invoices are refused on a chain without one).
        filter_clause = (
            "WHERE ae.status = 'ACTIVE' AND ae.embedding_model = $3 "
            "AND EXISTS (SELECT 1 FROM agent_payout_addresses p WHERE p.agent_id = ae.agent_id "
            "AND p.replaced_at IS NULL AND p.readiness_status = 'READY' "
            "AND p.chain::text = ANY($4::text[]) "
            f"AND {_CHAIN_HAS_NETWORK_FEE})"
        )
        params: list[Any] = [
            str(embedding),
            top_k,
            self.embedding_model,
            [c.value for c in enabled_chains()],
        ]
        param_idx = 5

        if filters:
            if filters.get("category"):
                filter_clause += f" AND ae.category = ${param_idx}"
                params.append(filters["category"])
                param_idx += 1
            if filters.get("min_rating") is not None:
                filter_clause += f" AND ae.rating >= ${param_idx}"
                params.append(filters["min_rating"])
                param_idx += 1

        sql = f"""
            SELECT
                ae.agent_id,
                ae.name,
                ae.description,
                ae.category,
                ae.tags,
                ae.rating,
                ae.pricing,
                a.base_url,
                1 - (ae.embedding <=> $1::vector) AS similarity_score,
                ARRAY(
                    SELECT DISTINCT p.chain::text FROM agent_payout_addresses p
                    WHERE p.agent_id = ae.agent_id AND p.replaced_at IS NULL
                      AND p.readiness_status = 'READY' AND p.chain::text = ANY($4::text[])
                      AND {_CHAIN_HAS_NETWORK_FEE}
                    ORDER BY 1
                ) AS payable_chains
            FROM agent_embeddings ae
            JOIN agents a ON a.id = ae.agent_id
            {filter_clause}
            ORDER BY ae.embedding <=> $1::vector
            LIMIT $2
        """

        async with asyncpg_connection() as conn:
            rows = await conn.fetch(sql, *params)

        return [
            {
                # asyncpg returns uuid.UUID; ids are strings everywhere downstream
                # (the reranker's JSON prompt and its id lookup).
                "id": str(row["agent_id"]),
                "name": row["name"],
                "description": row["description"],
                "category": row["category"],
                "tags": row["tags"],
                "rating": float(row["rating"]),
                # asyncpg returns jsonb as a string; parse it back to dict
                "pricing": json.loads(row["pricing"])
                if isinstance(row["pricing"], str)
                else row["pricing"],
                "similarity_score": float(row["similarity_score"]),
                # For the live health check when the cache has no entry
                "base_url": row["base_url"],
                "payable_chains": list(row["payable_chains"] or []),
            }
            for row in rows
        ]
