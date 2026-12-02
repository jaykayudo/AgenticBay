"""Embedding providers (D-28): text in, vectors out, behind one interface.

Anthropic and DeepSeek have no embeddings API, so embeddings are configured on
their own (`EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`), separately from the LLM.
Vectors from different models live in different spaces: every stored vector
records the model that made it, and search only compares vectors of the
current model (see `app.cli reindex-embeddings`).
"""

from __future__ import annotations

import abc
from collections.abc import Callable, Sequence
from typing import Any, ClassVar, Literal

import httpx
import voyageai

from app.core.config import settings

InputKind = Literal["query", "document"]

# Output sizes of common models; other models report theirs on the first call,
# or set EMBEDDING_DIMENSION.
KNOWN_DIMENSIONS: dict[str, int] = {
    "voyage-3": 1024,
    "voyage-3-large": 1024,
    "voyage-3-lite": 512,
    "voyage-3.5": 1024,
    "voyage-3.5-lite": 1024,
    "voyage-code-3": 1024,
    "nomic-embed-text": 768,
    "mxbai-embed-large": 1024,
    "all-minilm": 384,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


class EmbeddingProviderError(RuntimeError):
    """An embedding request failed or returned unusable vectors."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider


class BaseEmbeddingProvider(abc.ABC):
    """Contract every embedding provider implements."""

    provider_name: ClassVar[str]
    #: Most texts sent in one request.
    batch_size: ClassVar[int] = 64

    def __init__(self, model: str, *, dimension: int | None = None) -> None:
        if not model:
            raise ValueError(f"{type(self).__name__} requires a model name")
        self.model = model
        self._dimension = dimension or KNOWN_DIMENSIONS.get(model)

    @property
    def dimension(self) -> int | None:
        """Length of this model's vectors, once known."""
        return self._dimension

    @abc.abstractmethod
    async def _embed(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        """Vectors for one batch, in input order."""

    async def aclose(self) -> None:
        """Release network resources held by the provider."""

    async def embed_query(self, text: str) -> list[float]:
        """The vector for a search query."""
        (vector,) = await self._embed_all([text], "query")
        return vector

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for documents to index, in input order, batched."""
        return await self._embed_all(texts, "document")

    async def _embed_all(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            result = await self._embed(batch, kind)
            if len(result) != len(batch):
                raise EmbeddingProviderError(
                    self.provider_name, f"got {len(result)} vectors for {len(batch)} texts"
                )
            vectors.extend(self._checked(v) for v in result)
        return vectors

    def _checked(self, vector: Sequence[Any]) -> list[float]:
        values = [float(x) for x in vector]
        if not values:
            raise EmbeddingProviderError(self.provider_name, "empty vector")
        if self._dimension is None:
            self._dimension = len(values)
        elif len(values) != self._dimension:
            raise EmbeddingProviderError(
                self.provider_name,
                f"{self.model} returned {len(values)} dimensions, expected {self._dimension}",
            )
        return values

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self.model!r})"


class VoyageEmbeddings(BaseEmbeddingProvider):
    """Voyage AI (the default). Queries and documents are embedded differently."""

    provider_name = "voyage"
    batch_size = 128

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        dimension: int | None = None,
        client: Any | None = None,
    ) -> None:
        super().__init__(model, dimension=dimension)
        self._api_key = api_key or None
        self._client = client

    @property
    def client(self) -> Any:
        """The SDK client, built on first use: it refuses to exist without an API key."""
        if self._client is None:
            # api_key=None lets the SDK read VOYAGE_API_KEY from the environment.
            self._client = voyageai.AsyncClient(api_key=self._api_key)  # type: ignore[attr-defined]
        return self._client

    async def _embed(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        try:
            result = await self.client.embed(texts=list(texts), model=self.model, input_type=kind)
        except Exception as exc:
            raise EmbeddingProviderError(self.provider_name, str(exc)) from exc
        return [list(v) for v in result.embeddings]


class _HttpEmbeddings(BaseEmbeddingProvider):
    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        dimension: int | None = None,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(model, dimension=dimension)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self.client.post(path, json=payload)
        except httpx.HTTPError as exc:
            raise EmbeddingProviderError(self.provider_name, f"request failed: {exc!r}") from exc
        if resp.status_code >= 400:
            raise EmbeddingProviderError(
                self.provider_name, f"HTTP {resp.status_code}: {resp.text[:500]}"
            )
        try:
            body: dict[str, Any] = resp.json()
        except ValueError as exc:
            raise EmbeddingProviderError(
                self.provider_name, f"unexpected response body: {resp.text[:500]}"
            ) from exc
        return body

    async def aclose(self) -> None:
        await self.client.aclose()


class OllamaEmbeddings(_HttpEmbeddings):
    """Local models served by Ollama (`nomic-embed-text`, `mxbai-embed-large`, ...)."""

    provider_name = "ollama"

    async def _embed(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        body = await self._post("/api/embed", {"model": self.model, "input": list(texts)})
        try:
            return [list(v) for v in body["embeddings"]]
        except (KeyError, TypeError) as exc:
            raise EmbeddingProviderError(self.provider_name, f"unexpected body: {body}") from exc


class OpenAIEmbeddings(_HttpEmbeddings):
    """OpenAI's `/embeddings` endpoint, or any server compatible with it."""

    provider_name = "openai"

    async def _embed(self, texts: Sequence[str], kind: InputKind) -> list[list[float]]:
        body = await self._post("/embeddings", {"model": self.model, "input": list(texts)})
        try:
            items = sorted(body["data"], key=lambda item: item["index"])
            return [list(item["embedding"]) for item in items]
        except (KeyError, TypeError) as exc:
            raise EmbeddingProviderError(self.provider_name, f"unexpected body: {body}") from exc


def _voyage(model: str) -> BaseEmbeddingProvider:
    return VoyageEmbeddings(
        model, api_key=settings.VOYAGE_API_KEY, dimension=settings.EMBEDDING_DIMENSION
    )


def _ollama(model: str) -> BaseEmbeddingProvider:
    return OllamaEmbeddings(
        model,
        base_url=settings.OLLAMA_BASE_URL,
        dimension=settings.EMBEDDING_DIMENSION,
        timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS,
    )


def _openai(model: str) -> BaseEmbeddingProvider:
    if not settings.OPENAI_API_KEY:
        raise ValueError("EMBEDDING_PROVIDER=openai requires OPENAI_API_KEY")
    return OpenAIEmbeddings(
        model,
        base_url=settings.OPENAI_BASE_URL,
        api_key=settings.OPENAI_API_KEY,
        dimension=settings.EMBEDDING_DIMENSION,
        timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS,
    )


# Register new embedding providers here.
EMBEDDING_PROVIDERS: dict[str, Callable[[str], BaseEmbeddingProvider]] = {
    "voyage": _voyage,
    "ollama": _ollama,
    "openai": _openai,
}


def get_embedding_provider(
    provider: str | None = None, *, model: str | None = None
) -> BaseEmbeddingProvider:
    """Build the configured embedding provider (`EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`)."""
    name = (provider or settings.EMBEDDING_PROVIDER).strip().lower()
    try:
        builder = EMBEDDING_PROVIDERS[name]
    except KeyError:
        raise ValueError(
            f"Unknown embedding provider {name!r}; expected one of {sorted(EMBEDDING_PROVIDERS)}"
        ) from None
    return builder(model or settings.EMBEDDING_MODEL)
