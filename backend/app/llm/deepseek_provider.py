from __future__ import annotations

import httpx

from app.llm.openai_compatible import OpenAICompatibleProvider

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"


class DeepSeekProvider(OpenAICompatibleProvider):
    """
    DeepSeek hosted models (``deepseek-chat``, ``deepseek-reasoner``) via the
    DeepSeek OpenAI-compatible API. For ``deepseek-reasoner`` the reasoning is
    returned separately and only the final answer is used; note that its
    reasoning also counts against ``max_tokens``.
    """

    provider_name = "deepseek"
    # DeepSeek's JSON mode guarantees a JSON object, not a schema.
    structured_mode = "json_object"

    def __init__(
        self,
        model: str,
        *,
        api_key: str,
        base_url: str = DEFAULT_DEEPSEEK_BASE_URL,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("DeepSeekProvider requires an API key (set DEEPSEEK_API_KEY)")
        super().__init__(model, base_url=base_url, api_key=api_key, timeout=timeout, client=client)
