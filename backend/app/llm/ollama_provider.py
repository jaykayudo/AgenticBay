from __future__ import annotations

import httpx

from app.llm.openai_compatible import OpenAICompatibleProvider

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"


class OllamaProvider(OpenAICompatibleProvider):
    """
    Locally served models (llama, qwen, mistral, deepseek-r1, ...) through
    Ollama's OpenAI-compatible endpoint at ``{base_url}/v1``. No API key is
    needed; the model must already be pulled (``ollama pull <model>``).
    """

    provider_name = "ollama"

    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            model,
            base_url=f"{base_url.rstrip('/')}/v1",
            timeout=timeout,
            client=client,
        )
