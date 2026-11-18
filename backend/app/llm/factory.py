from __future__ import annotations

from collections.abc import Callable

from app.core.config import settings
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.base import BaseLLMProvider
from app.llm.deepseek_provider import DeepSeekProvider
from app.llm.ollama_provider import OllamaProvider


def _anthropic(model: str | None) -> BaseLLMProvider:
    return AnthropicProvider(
        model=model or settings.ANTHROPIC_MODEL,
        api_key=settings.ANTHROPIC_API_KEY or None,
        effort=settings.ANTHROPIC_EFFORT or None,
    )


def _ollama(model: str | None) -> BaseLLMProvider:
    return OllamaProvider(
        model=model or settings.OLLAMA_MODEL,
        base_url=settings.OLLAMA_BASE_URL,
        timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS,
    )


def _deepseek(model: str | None) -> BaseLLMProvider:
    return DeepSeekProvider(
        model=model or settings.DEEPSEEK_MODEL,
        api_key=settings.DEEPSEEK_API_KEY,
        base_url=settings.DEEPSEEK_BASE_URL,
        timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS,
    )


# Register new providers here.
PROVIDERS: dict[str, Callable[[str | None], BaseLLMProvider]] = {
    "anthropic": _anthropic,
    "ollama": _ollama,
    "deepseek": _deepseek,
}


def get_llm_provider(provider: str | None = None, *, model: str | None = None) -> BaseLLMProvider:
    """
    Build the configured LLM provider.

    ``provider`` defaults to ``settings.LLM_PROVIDER`` and ``model`` to that
    provider's ``*_MODEL`` setting.
    """
    name = (provider or settings.LLM_PROVIDER).strip().lower()
    try:
        builder = PROVIDERS[name]
    except KeyError:
        raise ValueError(
            f"Unknown LLM provider {name!r}; expected one of {sorted(PROVIDERS)}"
        ) from None
    return builder(model)
