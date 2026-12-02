"""Embedding providers behind `BaseEmbeddingProvider` (D-28). No network."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.core.config import settings
from app.llm.embeddings import (
    EmbeddingProviderError,
    OllamaEmbeddings,
    OpenAIEmbeddings,
    VoyageEmbeddings,
    get_embedding_provider,
)


def _voyage(*batches: list[list[float]], model: str = "voyage-test") -> VoyageEmbeddings:
    client = MagicMock()
    client.embed = AsyncMock(side_effect=[MagicMock(embeddings=b) for b in batches])
    return VoyageEmbeddings(model, client=client)


async def test_voyage_query_and_document_input_types() -> None:
    provider = _voyage([[1, 2]], [[3, 4], [5, 6]])

    query = await provider.embed_query("find a translator")
    docs = await provider.embed_documents(["a", "b"])

    assert query == [1.0, 2.0]
    assert docs == [[3.0, 4.0], [5.0, 6.0]]
    first, second = provider.client.embed.call_args_list
    assert first.kwargs == {
        "texts": ["find a translator"],
        "model": "voyage-test",
        "input_type": "query",
    }
    assert second.kwargs["input_type"] == "document"
    assert provider.dimension == 2


async def test_documents_are_sent_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(VoyageEmbeddings, "batch_size", 2)
    provider = _voyage([[1.0], [2.0]], [[3.0]])

    vectors = await provider.embed_documents(["a", "b", "c"])

    assert vectors == [[1.0], [2.0], [3.0]]
    assert [c.kwargs["texts"] for c in provider.client.embed.call_args_list] == [["a", "b"], ["c"]]


async def test_empty_document_list_makes_no_request() -> None:
    provider = _voyage()

    assert await provider.embed_documents([]) == []
    provider.client.embed.assert_not_called()


async def test_known_model_dimension_is_enforced() -> None:
    provider = _voyage([[0.1, 0.2]], model="voyage-3")
    assert provider.dimension == 1024

    with pytest.raises(EmbeddingProviderError, match="expected 1024"):
        await provider.embed_query("x")


async def test_vector_count_mismatch_raises() -> None:
    provider = _voyage([[1.0]])

    with pytest.raises(EmbeddingProviderError, match="1 vectors for 2 texts"):
        await provider.embed_documents(["a", "b"])


async def test_voyage_errors_are_wrapped() -> None:
    client = MagicMock()
    client.embed = AsyncMock(side_effect=RuntimeError("rate limited"))
    provider = VoyageEmbeddings("voyage-3", client=client)

    with pytest.raises(EmbeddingProviderError, match="rate limited"):
        await provider.embed_query("x")


async def test_voyage_without_api_key_fails_on_use_not_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY_PATH", raising=False)

    provider = VoyageEmbeddings("voyage-3", api_key="")

    with pytest.raises(EmbeddingProviderError, match="API key"):
        await provider.embed_query("x")


def _http(cls: Any, body: dict[str, Any], captured: list[httpx.Request], **kwargs: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=body)

    provider = cls("model-x", base_url="http://embed.local/v1", **kwargs)
    provider.client._transport = httpx.MockTransport(handler)
    return provider


async def test_ollama_embed_endpoint() -> None:
    captured: list[httpx.Request] = []
    provider = _http(OllamaEmbeddings, {"embeddings": [[0.5, 0.5]]}, captured)

    assert await provider.embed_query("hello") == [0.5, 0.5]
    assert str(captured[0].url) == "http://embed.local/v1/api/embed"
    assert json.loads(captured[0].content) == {"model": "model-x", "input": ["hello"]}


async def test_openai_embeddings_endpoint_orders_by_index() -> None:
    captured: list[httpx.Request] = []
    body = {"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}
    provider = _http(OpenAIEmbeddings, body, captured, api_key="sk-test")

    assert await provider.embed_documents(["a", "b"]) == [[1.0], [2.0]]
    assert str(captured[0].url) == "http://embed.local/v1/embeddings"
    assert captured[0].headers["Authorization"] == "Bearer sk-test"


async def test_http_error_raises() -> None:
    provider = OllamaEmbeddings("m", base_url="http://embed.local")
    provider.client._transport = httpx.MockTransport(lambda r: httpx.Response(500, text="boom"))

    with pytest.raises(EmbeddingProviderError, match="HTTP 500"):
        await provider.embed_query("x")


async def test_factory_uses_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "nomic-embed-text")

    provider = get_embedding_provider()

    assert isinstance(provider, OllamaEmbeddings)
    assert (provider.model, provider.dimension) == ("nomic-embed-text", 768)
    await provider.aclose()


async def test_factory_dimension_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSION", 256)

    provider = get_embedding_provider("voyage", model="voyage-custom")

    assert provider.dimension == 256


async def test_factory_openai_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_embedding_provider("openai", model="text-embedding-3-small")


async def test_factory_unknown_provider() -> None:
    with pytest.raises(ValueError, match="Unknown embedding provider 'cohere'"):
        get_embedding_provider("cohere")
