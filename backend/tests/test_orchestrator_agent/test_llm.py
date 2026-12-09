"""
Unit tests for OrchestratorLLM.

OrchestratorLLM is built with a FakeProvider (a BaseLLMProvider that returns
scripted text and records each request), so no real LLM API is ever called.

Covers:
  enrich_search_query  — strips whitespace, forwards raw query, requests temperature 0
  rerank_agents        — empty list, sorting by score, JSON parse fallback, merges match_reason
  JSON parsing         — tolerates ```json fenced output from non-Claude models
  provider wiring      — defaults to the configured provider
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from app.agents.orchestrator.llm import OrchestratorLLM
from app.llm import BaseLLMProvider, LLMMessage, LLMResponse, LLMResult

pytestmark = [pytest.mark.asyncio]


# ── Helpers ───────────────────────────────────────────────────────────────────


class FakeProvider(BaseLLMProvider):
    provider_name = "fake"

    def __init__(self, text: str = "") -> None:
        super().__init__("fake-model")
        self.text = text
        self.calls: list[dict[str, Any]] = []

    async def _complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "system": system,
                "messages": list(messages),
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        return LLMResponse(text=self.text, model=self.model)

    async def _complete_with_tools(self, **kwargs: Any) -> LLMResult:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


def _make_llm(text: str = "") -> tuple[OrchestratorLLM, FakeProvider]:
    provider = FakeProvider(text)
    return OrchestratorLLM(provider=provider), provider


# ═══════════════════════════════════════════════════════════════════════════════
# enrich_search_query
# ═══════════════════════════════════════════════════════════════════════════════


async def test_enrich_search_query_returns_stripped_text() -> None:
    llm, _ = _make_llm("  AI text summarization NLP service  ")

    result = await llm.enrich_search_query("summarize text")

    assert result == "AI text summarization NLP service"


async def test_enrich_search_query_calls_llm_once() -> None:
    llm, provider = _make_llm("enriched")

    await llm.enrich_search_query("my query")

    assert len(provider.calls) == 1


async def test_enrich_search_query_includes_raw_query_in_message() -> None:
    llm, provider = _make_llm("enriched")

    await llm.enrich_search_query("my special raw query")

    message = provider.calls[0]["messages"][0]
    assert message.role == "user"
    assert "my special raw query" in message.content


async def test_enrich_search_query_requests_temperature_zero() -> None:
    llm, provider = _make_llm("q")

    await llm.enrich_search_query("q")

    assert provider.calls[0]["temperature"] == 0


# ═══════════════════════════════════════════════════════════════════════════════
# rerank_agents
# ═══════════════════════════════════════════════════════════════════════════════


async def test_rerank_agents_empty_list_returns_empty_without_llm_call() -> None:
    llm, provider = _make_llm()

    result = await llm.rerank_agents(original_query="find agent", agents=[])

    assert result == []
    assert provider.calls == []


async def test_rerank_agents_sorts_by_relevance_score_descending() -> None:
    agents = [
        {"id": "a1", "name": "Low", "description": "d", "rating": 4.0, "pricing": {}},
        {"id": "a2", "name": "High", "description": "d", "rating": 4.5, "pricing": {}},
        {"id": "a3", "name": "Mid", "description": "d", "rating": 4.2, "pricing": {}},
    ]
    rankings = [
        {"id": "a1", "relevance_score": 0.3, "match_reason": "low"},
        {"id": "a2", "relevance_score": 0.9, "match_reason": "best"},
        {"id": "a3", "relevance_score": 0.6, "match_reason": "mid"},
    ]
    llm, _ = _make_llm(json.dumps(rankings))

    result = await llm.rerank_agents("query", agents)

    assert [a["id"] for a in result] == ["a2", "a3", "a1"]


async def test_rerank_agents_accepts_uuid_ids() -> None:
    """Search rows may carry uuid.UUID ids; the prompt and the id lookup use strings."""
    first, second = uuid.uuid4(), uuid.uuid4()
    agents = [
        {"id": first, "name": "A", "description": "d", "rating": 4.0, "pricing": {}},
        {"id": second, "name": "B", "description": "d", "rating": 4.5, "pricing": {}},
    ]
    rankings = [
        {"id": str(second), "relevance_score": 0.9, "match_reason": "best"},
        {"id": str(first), "relevance_score": 0.4, "match_reason": "ok"},
    ]
    llm, _ = _make_llm(json.dumps(rankings))

    result = await llm.rerank_agents("query", agents)

    assert [a["name"] for a in result] == ["B", "A"]


async def test_rerank_agents_merges_match_reason_into_agent() -> None:
    agents = [{"id": "a1", "name": "X", "description": "d", "rating": 4.0, "pricing": {}}]
    rankings = [{"id": "a1", "relevance_score": 0.8, "match_reason": "perfect fit for data work"}]
    llm, _ = _make_llm(json.dumps(rankings))

    result = await llm.rerank_agents("query", agents)

    assert result[0]["match_reason"] == "perfect fit for data work"
    assert result[0]["relevance_score"] == 0.8


async def test_rerank_agents_returns_original_list_on_json_parse_error() -> None:
    agents = [{"id": "a1", "name": "X", "description": "d", "rating": 4.0, "pricing": {}}]
    llm, _ = _make_llm("this is definitely not JSON at all")

    result = await llm.rerank_agents("query", agents)

    assert result == agents


async def test_rerank_agents_returns_original_list_when_json_is_not_an_array() -> None:
    agents = [{"id": "a1", "name": "X", "description": "d", "rating": 4.0, "pricing": {}}]
    llm, _ = _make_llm(json.dumps({"id": "a1", "relevance_score": 0.9}))

    result = await llm.rerank_agents("query", agents)

    assert result == agents


async def test_rerank_agents_accepts_code_fenced_json() -> None:
    agents = [{"id": "a1", "name": "X", "description": "d", "rating": 4.0, "pricing": {}}]
    rankings = [{"id": "a1", "relevance_score": 0.7, "match_reason": "ok"}]
    llm, _ = _make_llm(f"```json\n{json.dumps(rankings)}\n```")

    result = await llm.rerank_agents("query", agents)

    assert result[0]["relevance_score"] == 0.7


async def test_rerank_agents_preserves_all_original_agent_fields() -> None:
    agents = [
        {
            "id": "a1",
            "name": "DataBot",
            "description": "Analyzes data",
            "rating": 4.9,
            "pricing": {"task": 20},
            "similarity_score": 0.91,
        }
    ]
    rankings = [{"id": "a1", "relevance_score": 0.9, "match_reason": "good"}]
    llm, _ = _make_llm(json.dumps(rankings))

    result = await llm.rerank_agents("query", agents)

    assert result[0]["name"] == "DataBot"
    assert result[0]["rating"] == 4.9
    assert result[0]["pricing"] == {"task": 20}


async def test_rerank_agents_skips_ids_not_in_original_list() -> None:
    """LLM may hallucinate extra agent IDs — they must be silently ignored."""
    agents = [{"id": "real-id", "name": "X", "description": "d", "rating": 4.0, "pricing": {}}]
    rankings = [
        {"id": "real-id", "relevance_score": 0.8, "match_reason": "ok"},
        {"id": "hallucinated-id", "relevance_score": 1.0, "match_reason": "fake"},
    ]
    llm, _ = _make_llm(json.dumps(rankings))

    result = await llm.rerank_agents("query", agents)

    assert len(result) == 1
    assert result[0]["id"] == "real-id"


# ═══════════════════════════════════════════════════════════════════════════════
# provider wiring
# ═══════════════════════════════════════════════════════════════════════════════


async def test_defaults_to_configured_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeProvider()
    requested: dict[str, Any] = {}

    def _factory(**kwargs: Any) -> FakeProvider:
        requested.update(kwargs)
        return fake

    monkeypatch.setattr("app.agents.orchestrator.llm.get_llm_provider", _factory)

    llm = OrchestratorLLM()

    assert llm.provider is fake
    assert requested == {"purpose": "orchestrator"}
