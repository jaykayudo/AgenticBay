from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

from app.core.redis import get_redis
from app.llm import AssistantMsg, ChatMessage, ToolResultMsg, UserMsg
from app.llm.types import CHAT_MESSAGES

logger = logging.getLogger(__name__)

_MEMORY_TTL = 60 * 60 * 24  # 24 hours
# v2: provider-neutral messages (D-28). Keys from before (Anthropic format, no
# version) are never read again and expire within their 24h TTL.
_KEY_PREFIX = "user_agent_memory:v2"


class SessionMemory:
    """
    Redis-backed conversation history for the LLM across turns, stored as
    provider-neutral messages (`app.llm.types`), so the provider can change
    between turns.
    Key: user_agent_memory:v2:{session_id}
    Value: JSON array of neutral messages.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._key = f"{_KEY_PREFIX}:{session_id}"

    async def add_user_message(self, content: str) -> None:
        """Append the user's message to the conversation."""
        await self._append(UserMsg(text=content))

    async def add_assistant_message(self, message: AssistantMsg) -> None:
        """Append the model's reply (text and tool calls) to the conversation."""
        await self._append(message)

    async def add_tool_result(
        self, tool_call_id: str, result: dict[str, Any], *, is_error: bool = False
    ) -> None:
        """Append a tool result for the given tool call."""
        await self._append(
            ToolResultMsg(tool_call_id=tool_call_id, content=json.dumps(result), is_error=is_error)
        )

    async def add_system_context(self, context: str) -> None:
        """Inject an orchestrator event as a user-turn context block."""
        await self._append(UserMsg(text=f"[SYSTEM CONTEXT] {context}"))

    async def get_messages_for_llm(self) -> list[ChatMessage]:
        """The stored conversation; an unreadable history is dropped and starts afresh."""
        redis = await get_redis()
        raw = await redis.get(self._key)
        if not raw:
            return []
        try:
            return CHAT_MESSAGES.validate_json(raw)
        except ValidationError:
            logger.warning("[%s] Discarding unreadable conversation memory", self.session_id)
            await redis.delete(self._key)
            return []

    async def clear(self) -> None:
        """Delete the stored conversation."""
        redis = await get_redis()
        await redis.delete(self._key)

    async def _append(self, message: ChatMessage) -> None:
        messages = await self.get_messages_for_llm()
        messages.append(message)
        redis = await get_redis()
        await redis.set(self._key, CHAT_MESSAGES.dump_json(messages).decode(), ex=_MEMORY_TTL)
