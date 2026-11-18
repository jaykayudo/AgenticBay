"""
Shared implementation for providers exposing an OpenAI-compatible
``POST /chat/completions`` endpoint (DeepSeek, Ollama, and most others).
Uses plain httpx so no extra SDK is needed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import httpx

from app.llm.base import BaseLLMProvider, LLMMessage, LLMProviderError, LLMResponse, LLMUsage

# Some reasoning models (e.g. deepseek-r1 served by Ollama) inline their
# reasoning as <think>...</think> before the answer.
_THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)


class OpenAICompatibleProvider(BaseLLMProvider):
    provider_name = "openai-compatible"

    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(model)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                *({"role": m.role, "content": m.content} for m in messages),
            ],
            "max_tokens": max_tokens,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature

        try:
            resp = await self.client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError(self.provider_name, f"request failed: {exc!r}") from exc

        if resp.status_code >= 400:
            raise LLMProviderError(
                self.provider_name, f"HTTP {resp.status_code}: {resp.text[:500]}"
            )

        try:
            data: dict[str, Any] = resp.json()
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(
                self.provider_name, f"unexpected response body: {resp.text[:500]}"
            ) from exc

        text = _THINK_BLOCK.sub("", content)
        if not text.strip():
            raise LLMProviderError(
                self.provider_name,
                f"response contained no text (finish_reason={choice.get('finish_reason')})",
            )

        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            model=str(data.get("model") or self.model),
            stop_reason=choice.get("finish_reason"),
            usage=LLMUsage(
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
            ),
        )

    async def aclose(self) -> None:
        await self.client.aclose()
