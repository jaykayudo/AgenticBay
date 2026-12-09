"""
Unit tests for VectorSearch.

Voyage AI client and asyncpg connections are fully mocked — no real
network calls or database queries are made.

Covers:
  search()       — happy path, empty results, Voyage API error, DB error,
                   input_type="query" used for embedding, top_k respected
  embed_document() — document embedding used by AgentIndexService
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agents.orchestrator.vector_search import VectorSearch
from app.llm.embeddings import VoyageEmbeddings
from app.services.health_client import HealthCheckResult

pytestmark = [pytest.mark.asyncio]


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_vs() -> VectorSearch:
    """Construct VectorSearch without __init__; the Voyage SDK client (`_vo`) is an AsyncMock."""
    vs = VectorSearch.__new__(VectorSearch)
    vs._vo = AsyncMock()  # type: ignore[attr-defined]
    # A model with no built-in size, so each test's vector length is accepted.
    vs._embeddings = VoyageEmbeddings("voyage-test", client=vs._vo)  # type: ignore[attr-defined]
    vs._health_client = AsyncMock()
    vs._health_client.is_healthy_from_cache.return_value = True
    vs._health_client.check.return_value = HealthCheckResult(
        healthy=True,
        ready=True,
        status="ok",
        reason=None,
        agent_version="test",
        active_sessions=0,
        response_time_ms=1.0,
    )
    vs._health_client.set_cached.return_value = None
    return vs


def _voyage_result(embedding: list[float]) -> MagicMock:
    result = MagicMock()
    result.embeddings = [embedding]
    return result


def _fake_conn(rows: list[dict[str, Any]] | None = None, execute_ok: bool = True):
    """Return an async context manager that yields a fake asyncpg connection."""
    rows = rows or []

    # Build mock Record objects with dict-style access
    fake_rows = []
    for row in rows:
        record = MagicMock()
        record.__getitem__ = lambda self, key, r=row: r[key]
        fake_rows.append(record)

    conn = AsyncMock()
    conn.fetch = AsyncMock(return_value=fake_rows)
    conn.execute = AsyncMock()

    @asynccontextmanager
    async def _ctx():
        yield conn

    return _ctx, conn


def _failing_conn(exc: Exception):
    """Return an async context manager whose fetch/execute raises exc."""

    @asynccontextmanager
    async def _ctx():
        conn = AsyncMock()
        conn.fetch = AsyncMock(side_effect=exc)
        conn.execute = AsyncMock(side_effect=exc)
        yield conn

    return _ctx


# ═══════════════════════════════════════════════════════════════════════════════
# search()
# ═══════════════════════════════════════════════════════════════════════════════


async def test_search_returns_agent_list_on_success() -> None:
    vs = _make_vs()
    embedding = [0.1, 0.2, 0.3]
    agent_id = uuid.uuid4()  # asyncpg returns UUID columns as uuid.UUID

    vs._vo.embed = AsyncMock(return_value=_voyage_result(embedding))

    db_rows = [
        {
            "agent_id": agent_id,
            "name": "DataBot",
            "description": "Analyzes data",
            "category": "analytics",
            "tags": ["data", "ml"],
            "rating": 4.8,
            "pricing": json.dumps({"analysis": 20}),
            "base_url": "https://databot.example",
            "similarity_score": 0.95,
            "payable_chains": ["ARC"],
        }
    ]
    ctx, _ = _fake_conn(db_rows)

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        results = await vs.search("find data agent")

    assert len(results) == 1
    assert results[0]["id"] == str(agent_id)
    assert results[0]["base_url"] == "https://databot.example"
    assert results[0]["name"] == "DataBot"
    assert results[0]["similarity_score"] == 0.95


async def test_search_returns_empty_list_when_no_matches() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.0] * 128))

    ctx, _ = _fake_conn([])  # empty rows

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        results = await vs.search("unlikely query")

    assert results == []


async def test_search_parses_jsonb_pricing_string() -> None:
    """asyncpg sometimes returns JSONB columns as strings; VectorSearch must parse them."""
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1]))

    db_rows = [
        {
            "agent_id": uuid.uuid4(),
            "name": "X",
            "description": "Y",
            "category": "cat",
            "tags": [],
            "rating": 4.0,
            "pricing": '{"task": 10}',  # JSON string as returned by asyncpg
            "base_url": "https://x.example",
            "similarity_score": 0.8,
            "payable_chains": ["ARC"],
        }
    ]
    ctx, _ = _fake_conn(db_rows)

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        results = await vs.search("query")

    assert results[0]["pricing"] == {"task": 10}


async def test_search_returns_empty_list_on_voyage_error() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(side_effect=RuntimeError("Voyage API unavailable"))

    results = await vs.search("query")

    assert results == []


async def test_search_returns_empty_list_on_db_error() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1, 0.2]))

    ctx = _failing_conn(ConnectionError("DB unavailable"))

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        results = await vs.search("query")

    assert results == []


async def test_search_embeds_with_query_input_type() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1] * 64))

    ctx, _ = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("test query")

    vs._vo.embed.assert_called_once()
    call_kwargs = vs._vo.embed.call_args.kwargs
    assert call_kwargs.get("input_type") == "query"


async def test_search_passes_text_to_embed() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.0]))

    ctx, _ = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("specific query text")

    call_kwargs = vs._vo.embed.call_args.kwargs
    assert "specific query text" in call_kwargs.get("texts", [])


async def test_search_respects_top_k_parameter() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1] * 32))

    ctx, conn_mock = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("query", top_k=3)

    call_args = conn_mock.fetch.call_args[0]
    # Vector search fetches extra candidates before health filtering.
    assert 6 in call_args


async def test_search_default_top_k_is_ten() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.0] * 16))

    ctx, conn_mock = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("query")

    call_args = conn_mock.fetch.call_args[0]
    assert 20 in call_args


# ═══════════════════════════════════════════════════════════════════════════════
# embed_document()  (indexing itself lives in AgentIndexService)
# ═══════════════════════════════════════════════════════════════════════════════


async def test_embed_document_uses_document_input_type() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.5, 0.25]))

    embedding = await vs.embed_document("AgentName. The description")

    assert embedding == [0.5, 0.25]
    call_kwargs = vs._vo.embed.call_args.kwargs
    assert call_kwargs.get("input_type") == "document"
    assert call_kwargs.get("texts") == ["AgentName. The description"]


async def test_search_only_compares_vectors_of_the_current_model() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1]))
    ctx, conn_mock = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("query", filters={"category": "legal"})

    sql, *params = conn_mock.fetch.call_args[0]
    assert "ae.embedding_model = $3" in sql
    assert "ae.category = $5" in sql
    assert params[2:] == ["voyage-test", ["ARC", "SOLANA", "STELLAR"], "legal"]


async def test_search_lists_only_agents_payable_on_an_enabled_chain() -> None:
    vs = _make_vs()
    vs._vo.embed = AsyncMock(return_value=_voyage_result([0.1]))
    ctx, conn_mock = _fake_conn([])

    with patch("app.agents.orchestrator.vector_search.asyncpg_connection", ctx):
        await vs.search("query")

    sql = conn_mock.fetch.call_args[0][0]
    assert "agent_payout_addresses" in sql and "readiness_status = 'READY'" in sql
    assert "AS payable_chains" in sql
