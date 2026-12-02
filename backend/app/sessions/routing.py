"""New-session routing (D-25): does a prompt fit the connected agent?

A session keeps one agent. When the user asks for something the agent can't do,
`check_prompt_fit` asks the LLM (structured output) whether the prompt fits one of
the agent's actions. If it clearly doesn't, a new session is created with the
prompt as its `initial_prompt` and its id is returned for a redirect; the old
session stays open. When the model isn't sure, the user agent asks the user.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import SESSIONS_REDIRECT_MIN_CONFIDENCE, platform_settings
from app.llm import BaseLLMProvider, get_llm_provider
from app.models.sessions import Session, SessionPhase
from app.models.users import User
from app.sessions.errors import InvalidPhaseError
from app.sessions.service import SessionService, agent_for_connect

PURPOSE_PROMPT_FIT = "prompt_fit"

_SYSTEM = """You decide whether a user's request can be handled by one specific service
agent in a marketplace. You get the agent's capability document and its listed actions.
Answer `fits: true` only if one of the actions (or the capability document) clearly covers
the request; then name that action. `confidence` is how sure you are (0 to 1), in either
direction. `reason` is one short sentence for the user."""


class PromptFit(BaseModel):
    """The model's verdict."""

    fits: bool
    action: str | None = None
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=500)


@dataclass(frozen=True)
class RoutingResult:
    """What to do with the prompt."""

    fits: bool
    action: str | None
    confidence: float
    reason: str
    # Set when a new session was created for the prompt: send the user there.
    redirect_session_id: uuid.UUID | None = None
    # The model wasn't sure: the user agent should ask the user.
    ask_user: bool = False


async def check_prompt_fit(
    db: AsyncSession,
    session: Session,
    user: User,
    prompt: str,
    *,
    provider: BaseLLMProvider | None = None,
) -> RoutingResult:
    """Judge `prompt` against the session's agent; redirect it to a new session if needed."""
    if session.phase == SessionPhase.CLOSED:
        raise InvalidPhaseError("The session is closed.")
    if session.agent_id is None:
        # No agent yet: any prompt fits (search will find one).
        return RoutingResult(True, None, 1.0, "No agent is connected yet.")
    agent = await agent_for_connect(db, session.agent_id)
    if agent is None:
        return RoutingResult(True, None, 0.0, "The agent is gone.", ask_user=True)
    actions = [{"name": a.name, "description": a.description} for a in agent.actions if a.is_active]
    capabilities = str((agent.capabilities_cache or {}).get("message", ""))
    llm = provider or get_llm_provider(
        purpose=PURPOSE_PROMPT_FIT, session_id=session.id, user_id=session.user_id
    )
    verdict = await llm.complete_structured(
        system=_SYSTEM,
        prompt=(
            f"Agent: {agent.name}\n{agent.description}\n\n"
            f"Actions:\n{json.dumps(actions, indent=2)}\n\n"
            f"Capability document:\n{capabilities[:6000]}\n\n"
            f"User request:\n{prompt}"
        ),
        schema=PromptFit,
        max_tokens=1024,
    )
    if verdict.fits:
        return RoutingResult(True, verdict.action, verdict.confidence, verdict.reason)
    threshold = await platform_settings.get(db, SESSIONS_REDIRECT_MIN_CONFIDENCE)
    if verdict.confidence < threshold:
        return RoutingResult(False, None, verdict.confidence, verdict.reason, ask_user=True)
    new_session = await SessionService(db).create(
        user, created_via=session.created_via, initial_prompt=prompt
    )
    return RoutingResult(
        False,
        None,
        verdict.confidence,
        verdict.reason,
        redirect_session_id=new_session.id,
    )
