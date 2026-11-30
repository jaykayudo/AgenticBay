"""Scoping every owner query to the caller's agents, and the client pseudonym.

Another owner's id is never an error that confirms it exists: it's an empty result,
or `OwnerNotFoundError` (404).
"""

from __future__ import annotations

import hashlib
import hmac
import uuid

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.agents import Agent


class OwnerNotFoundError(LookupError):
    """Not found among the caller's agents (whether or not it exists elsewhere)."""

    def __init__(self, what: str = "Not found.") -> None:
        super().__init__(what)
        self.message = what


def owned_agents_query(owner_id: uuid.UUID) -> Select[tuple[Agent]]:
    """The owner's agents that aren't deleted."""
    return select(Agent).where(Agent.owner_id == owner_id, Agent.deleted_at.is_(None))


def owned_agent_ids(owner_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    """A subquery of the owner's agent ids (deleted ones included: their history stays)."""
    return select(Agent.id).where(Agent.owner_id == owner_id)


async def owned_agent(
    db: AsyncSession, agent_id: uuid.UUID, owner_id: uuid.UUID, *, with_actions: bool = False
) -> Agent:
    """The owner's (not deleted) agent, or OwnerNotFoundError."""
    query = owned_agents_query(owner_id).where(Agent.id == agent_id)
    if with_actions:
        query = query.options(selectinload(Agent.actions))
    agent: Agent | None = await db.scalar(query)
    if agent is None:
        raise OwnerNotFoundError("Agent not found.")
    return agent


def client_pseudonym(user_id: uuid.UUID, agent_id: uuid.UUID) -> str:
    """ "Client 3F9A": stable per user and agent, not reversible, different per agent."""
    digest = hmac.new(
        settings.SECRET_KEY.encode(), f"{user_id}:{agent_id}".encode(), hashlib.sha256
    ).hexdigest()
    return f"Client {digest[:4].upper()}"


__all__ = [
    "OwnerNotFoundError",
    "client_pseudonym",
    "owned_agent",
    "owned_agent_ids",
    "owned_agents_query",
]
