from __future__ import annotations

import logging
from collections.abc import Sequence

from app.llm import BaseLLMProvider, ChatMessage, LLMResult, ToolSpec, get_llm_provider
from app.llm.usage import PURPOSE_USER_AGENT

logger = logging.getLogger(__name__)


class AgentLLM:
    """The user agent's tool-calling turns, on whichever provider `LLM_PROVIDER` names.

    The provider is built on first use, so an agent can be created (and tested)
    without provider credentials. Its calls are recorded in `llm_usage` under
    purpose `user_agent` with the chat session and user.
    """

    def __init__(
        self,
        *,
        session_id: str | None = None,
        user_id: str | None = None,
        provider: BaseLLMProvider | None = None,
    ) -> None:
        self.session_id = session_id
        self.user_id = user_id
        self._provider = provider

    @property
    def provider(self) -> BaseLLMProvider:
        """The provider, built from settings on first use."""
        if self._provider is None:
            self._provider = get_llm_provider(
                purpose=PURPOSE_USER_AGENT, session_id=self.session_id, user_id=self.user_id
            )
        return self._provider

    async def call_with_tools(
        self,
        *,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        system: str,
        max_tokens: int = 4096,
    ) -> LLMResult:
        """Run one model turn with the conversation, tools and system prompt."""
        return await self.provider.complete_with_tools(
            system=system, messages=messages, tools=tools, max_tokens=max_tokens
        )

    async def aclose(self) -> None:
        """Close the provider's HTTP client, if one was built."""
        if self._provider is not None:
            await self._provider.aclose()
            self._provider = None
