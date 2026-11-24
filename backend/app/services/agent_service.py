from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.agents import Agent, AgentAction, AgentHostingType, AgentStatus
from app.models.users import User
from app.schemas.agents import AgentSubmitRequest, AgentUpdateRequest
from app.services.agent_index_service import AgentIndexService
from app.services.agent_validator import AgentPrecheckResult, AgentValidator, normalize_base_url
from app.services.circle_client import CircleClient


class AgentServiceError(Exception):
    """Base exception for owner-facing agent operations."""


class AgentNotFoundError(AgentServiceError):
    """Raised when an agent does not exist."""


class AgentOwnershipError(AgentServiceError):
    """Raised when a user tries to mutate another owner's agent."""


class AgentConflictError(AgentServiceError):
    """Raised when an agent slug or base URL conflicts with another listing."""


class AgentWalletProvisionError(AgentServiceError):
    """Raised when Circle wallet provisioning fails."""


class AgentImageUploadError(AgentServiceError):
    """Raised when profile image upload fails."""


class AgentStateError(AgentServiceError):
    """Raised when an operation is not allowed in the agent's current status."""


@dataclass(frozen=True)
class AgentWallet:
    """The Circle wallet that receives an agent's payouts."""

    circle_wallet_id: str
    wallet_address: str


class ProfileImageStorage:
    """Small object-storage facade.

    Production deployments can replace this with S3/R2/GCS. For now, URL inputs are treated as
    already uploaded assets, while inline data is mapped to a deterministic CDN-style URL.
    """

    async def upload(
        self, *, agent_slug: str, image_url: str | None, image_data: str | None
    ) -> str | None:
        """Resolve the agent's profile image: keep a given URL, or turn a data:image upload into its
        CDN URL. None when neither is given.
        """
        if image_url:
            return str(image_url)
        if not image_data:
            return None
        if not image_data.startswith("data:image/"):
            raise AgentImageUploadError("Profile image data must be a data:image/* payload.")
        cdn_base_url = settings.AGENT_PROFILE_IMAGE_BASE_URL.rstrip("/")
        return f"{cdn_base_url}/{agent_slug}/profile-image"


class AgentWalletService:
    """Creates agents' Circle payout wallets."""

    def __init__(self, circle: CircleClient | None = None) -> None:
        self.circle = circle or CircleClient()

    async def create_wallet(self, *, agent_name: str) -> AgentWallet:
        """Create a Circle developer wallet for the agent's payouts."""
        try:
            wallet = await self.circle.create_developer_wallet(
                wallet_set_id=settings.CIRCLE_WALLET_SET_ID,
                blockchain=settings.BLOCKCHAIN,
                name=f"{agent_name} payout wallet",
            )
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError) as exc:
            raise AgentWalletProvisionError("Circle wallet could not be created.") from exc

        wallet_id = str(wallet.get("id") or "")
        wallet_address = str(wallet.get("address") or "")
        if not wallet_id or not wallet_address:
            raise AgentWalletProvisionError(
                "Circle wallet response did not include id and address."
            )

        return AgentWallet(circle_wallet_id=wallet_id, wallet_address=wallet_address)


def build_slug(name: str) -> str:
    """A URL slug from the agent's name, or a random one if the name has no usable characters."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or f"agent-{uuid.uuid4().hex[:8]}"


class AgentService:
    """Owner-facing agent listing: register, verify, update, pause and delete."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        validator: AgentValidator | None = None,
        wallet_service: AgentWalletService | None = None,
        index_service: AgentIndexService | None = None,
        image_storage: ProfileImageStorage | None = None,
    ) -> None:
        self.db = db
        self.validator = validator or AgentValidator()
        self.wallet_service = wallet_service or AgentWalletService()
        self.index_service = index_service or AgentIndexService(db)
        self.image_storage = image_storage or ProfileImageStorage()

    async def list_owner_agents(self, owner: User) -> list[Agent]:
        """The owner's agents, newest first, with their actions."""
        result = await self.db.execute(
            select(Agent)
            .where(Agent.owner_id == owner.id)
            .options(selectinload(Agent.actions))
            .order_by(Agent.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_agent(self, agent_id: uuid.UUID) -> Agent:
        """Load an agent with its actions, or raise AgentNotFoundError."""
        agent = await self._get_agent_with_actions(agent_id)
        if agent is None:
            raise AgentNotFoundError("Agent not found.")
        return agent

    async def validate_base_url(self, base_url: str) -> AgentPrecheckResult:
        """Key-less pre-submission check (GET /health only)."""
        return await self.validator.precheck(base_url)

    async def submit_agent(self, owner: User, payload: AgentSubmitRequest) -> Agent:
        """Register a listing as DRAFT. Its orchestrator key is issued here.

        The owner sets the key in the agent, then calls `verify_agent`.
        """
        base_url = normalize_base_url(str(payload.base_url))
        slug = payload.slug or build_slug(payload.name)
        await self._ensure_unique_listing(slug=slug, base_url=base_url)

        wallet = await self.wallet_service.create_wallet(agent_name=payload.name)
        profile_image_url = await self.image_storage.upload(
            agent_slug=slug,
            image_url=str(payload.profile_image_url) if payload.profile_image_url else None,
            image_data=payload.profile_image_data,
        )

        agent = Agent(
            owner_id=owner.id,
            name=payload.name,
            slug=slug,
            description=payload.description,
            profile_image_url=profile_image_url,
            hosting_type=AgentHostingType.EXTERNALLY_HOSTED,
            base_url=base_url,
            source_code_url=str(payload.source_code_url) if payload.source_code_url else None,
            status=AgentStatus.DRAFT,
            categories=payload.categories,
            tags=payload.tags,
            circle_wallet_id=wallet.circle_wallet_id,
            wallet_address=wallet.wallet_address,
            capabilities_cache=None,
            pricing_summary=payload.pricing_summary,
        )

        self.db.add(agent)
        await self.db.flush()

        for action_payload in payload.actions:
            self.db.add(
                AgentAction(
                    agent_id=agent.id,
                    name=action_payload.name,
                    description=action_payload.description,
                    input_schema=action_payload.input_schema,
                    output_schema=action_payload.output_schema,
                    price=(
                        Decimal(str(action_payload.price_usdc))
                        if action_payload.price_usdc is not None
                        else None
                    ),
                    is_active=True,
                )
            )

        # Indexed with its real status (DRAFT); search only returns ACTIVE rows.
        agent.embedding_id = await self.index_service.index(agent)
        await self.db.flush()
        created_agent = await self._get_agent_with_actions(agent.id)
        if created_agent is None:
            raise AgentNotFoundError("Agent was created but could not be reloaded.")
        return created_agent

    async def update_agent(
        self, owner: User, agent_id: uuid.UUID, payload: AgentUpdateRequest
    ) -> Agent:
        """Apply the owner's changes. A new base URL on a verified agent must pass the full check
        first; text changes re-index the agent.
        """
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)

        updates = payload.model_dump(exclude_unset=True)
        if "base_url" in updates:
            new_base_url = normalize_base_url(str(updates["base_url"]))
            if agent.status != AgentStatus.DRAFT:
                # A verified agent must pass the full check at its new address first.
                verification = await self.validator.verify(
                    new_base_url, agent.orchestrator_api_key
                )
                agent.capabilities_cache = verification.capabilities
                agent.agent_version = verification.health.agent_version
            agent.base_url = new_base_url
        if "name" in updates:
            agent.name = updates["name"]
        if "description" in updates:
            agent.description = updates["description"]
        if "source_code_url" in updates:
            agent.source_code_url = (
                str(updates["source_code_url"]) if updates["source_code_url"] else None
            )
        if "categories" in updates:
            agent.categories = updates["categories"]
        if "tags" in updates:
            agent.tags = updates["tags"]
        if "pricing_summary" in updates:
            agent.pricing_summary = updates["pricing_summary"]
        if "profile_image_url" in updates or "profile_image_data" in updates:
            agent.profile_image_url = await self.image_storage.upload(
                agent_slug=agent.slug,
                image_url=updates.get("profile_image_url"),
                image_data=updates.get("profile_image_data"),
            )

        if {"name", "description", "categories", "tags", "pricing_summary"} & updates.keys():
            agent.embedding_id = await self.index_service.index(agent)

        await self.db.flush()
        updated_agent = await self._get_agent_with_actions(agent.id)
        if updated_agent is None:
            raise AgentNotFoundError("Agent was updated but could not be reloaded.")
        return updated_agent

    async def delete_agent(self, owner: User, agent_id: uuid.UUID) -> None:
        """Delete the owner's agent and its search index row."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        await self.index_service.remove(agent.id)
        await self.db.delete(agent)
        await self.db.flush()

    async def verify_agent(self, owner: User, agent_id: uuid.UUID) -> Agent:
        """Run the full onboarding check with the listing's key; DRAFT → PENDING on success."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        if agent.status != AgentStatus.DRAFT:
            raise AgentStateError("Only DRAFT agents can be verified.")

        verification = await self.validator.verify(agent.base_url, agent.orchestrator_api_key)
        agent.capabilities_cache = verification.capabilities
        agent.agent_version = verification.health.agent_version
        agent.status = AgentStatus.PENDING
        await self.index_service.sync_status(agent)
        await self.db.flush()
        verified_agent = await self._get_agent_with_actions(agent.id)
        if verified_agent is None:
            raise AgentNotFoundError("Agent was verified but could not be reloaded.")
        return verified_agent

    async def set_status(self, owner: User, agent_id: uuid.UUID, status: AgentStatus) -> Agent:
        """Owners may only pause a live agent and resume a paused one."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        allowed = {
            (AgentStatus.ACTIVE, AgentStatus.PAUSED),
            (AgentStatus.PAUSED, AgentStatus.ACTIVE),
        }
        if (agent.status, status) not in allowed:
            raise AgentStateError(
                f"Owners can only pause an ACTIVE agent or resume a PAUSED one "
                f"(agent is {agent.status.value})."
            )
        agent.status = status
        await self.index_service.sync_status(agent)
        await self.db.flush()
        updated_agent = await self._get_agent_with_actions(agent.id)
        if updated_agent is None:
            raise AgentNotFoundError("Agent was updated but could not be reloaded.")
        return updated_agent

    async def get_wallet(self, agent_id: uuid.UUID) -> AgentWallet:
        """The agent's payout wallet, or raise AgentNotFoundError if it has none."""
        agent = await self.get_agent(agent_id)
        if not agent.circle_wallet_id or not agent.wallet_address:
            raise AgentNotFoundError("Agent wallet is not available.")
        return AgentWallet(
            circle_wallet_id=agent.circle_wallet_id, wallet_address=agent.wallet_address
        )

    async def get_analytics_summary(self, agent_id: uuid.UUID) -> dict[str, Any]:
        """Headline numbers for the agent's dashboard."""
        agent = await self.get_agent(agent_id)
        return {
            "agentId": str(agent.id),
            "agentName": agent.name,
            "status": agent.status.value,
            "totalJobs": agent.total_jobs,
            "successRate": float(agent.success_rate),
            "avgRating": float(agent.avg_rating),
            "totalEarned": float(agent.total_earned),
            "avgDurationSec": float(agent.avg_duration_sec)
            if agent.avg_duration_sec is not None
            else None,
        }

    async def _get_agent_with_actions(self, agent_id: uuid.UUID) -> Agent | None:
        result = await self.db.execute(
            select(Agent).where(Agent.id == agent_id).options(selectinload(Agent.actions))
        )
        return result.scalar_one_or_none()

    async def _ensure_unique_listing(self, *, slug: str, base_url: str) -> None:
        result = await self.db.execute(
            select(Agent).where((Agent.slug == slug) | (Agent.base_url == base_url))
        )
        if result.scalar_one_or_none() is not None:
            raise AgentConflictError("An agent with this slug or base URL already exists.")

    def _ensure_owner(self, agent: Agent, owner: User) -> None:
        if agent.owner_id != owner.id:
            raise AgentOwnershipError("Only the agent owner can perform this action.")
