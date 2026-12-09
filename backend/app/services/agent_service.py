from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.platform_settings import MARKETPLACE_CATEGORIES, platform_settings
from app.models.agents import Agent, AgentAction, AgentHostingType, AgentStatus
from app.models.jobs import Job
from app.models.users import User
from app.payments.payout import (
    PayoutAddressError,
    active_addresses,
    add_address,
    check_readiness,
    payable_chains,
)
from app.payments.registry import enabled_chains
from app.payments.tiers import TierPolicy
from app.schemas.agents import AgentSubmitRequest, AgentUpdateRequest
from app.services.agent_index_service import AgentIndexService
from app.services.agent_validator import (
    AgentPrecheckResult,
    AgentValidationError,
    AgentValidator,
    equivalent_base_urls,
    normalize_base_url,
)
from app.services.capabilities import (
    CapabilitiesError,
    check_accepted_payment,
    check_funding,
    parse_capabilities,
    sync_actions,
)
from app.sessions.states import JOB_OPEN


class AgentServiceError(Exception):
    """Base exception for owner-facing agent operations."""


class AgentNotFoundError(AgentServiceError):
    """Raised when an agent does not exist."""


class AgentOwnershipError(AgentServiceError):
    """Raised when a user tries to mutate another owner's agent."""


class AgentConflictError(AgentServiceError):
    """Raised when an agent slug or base URL conflicts with another listing."""


class AgentPayoutAddressError(AgentServiceError):
    """A payout address is invalid, or none can receive payments (C-2)."""


class AgentImageUploadError(AgentServiceError):
    """Raised when profile image upload fails."""


class AgentStateError(AgentServiceError):
    """Raised when an operation is not allowed in the agent's current status."""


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
        index_service: AgentIndexService | None = None,
        image_storage: ProfileImageStorage | None = None,
    ) -> None:
        self.db = db
        self.validator = validator or AgentValidator()
        self.index_service = index_service or AgentIndexService(db)
        self.image_storage = image_storage or ProfileImageStorage()

    async def list_owner_agents(self, owner: User) -> list[Agent]:
        """The owner's agents (not deleted), newest first, with their actions."""
        result = await self.db.execute(
            select(Agent)
            .where(Agent.owner_id == owner.id, Agent.deleted_at.is_(None))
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
        await self._check_categories(payload.categories)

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

        # Payout addresses can come now or later; verify needs one READY (C-2).
        for entry in payload.payout_addresses:
            try:
                await add_address(
                    self.db,
                    agent.id,
                    chain=entry.chain,
                    token=entry.token,
                    address=entry.address,
                    generated_in_browser=entry.generated_in_browser,
                    user_id=owner.id,
                )
            except PayoutAddressError as exc:
                raise AgentPayoutAddressError(str(exc)) from exc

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
            await self._ensure_unique_base_url(new_base_url, agent_id=agent.id)
            if agent.status != AgentStatus.DRAFT:
                # A verified agent must pass the full check at its new address first.
                verification = await self.validator.verify(new_base_url, agent.orchestrator_api_key)
                await self.apply_capabilities(agent, verification.capabilities)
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
            await self._check_categories(updates["categories"] or [], keep=agent.categories or [])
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
        """Soft-delete the owner's agent (Phase 16): it leaves search and the owner's
        lists, its payout addresses are retired, and its jobs and payouts stay as history.
        Refused while any of its jobs is still open."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        open_job = await self.db.scalar(
            select(Job.id).where(Job.agent_id == agent.id, Job.status.in_(JOB_OPEN)).limit(1)
        )
        if open_job is not None:
            raise AgentStateError(
                "This agent has jobs in progress: finish or cancel them before deleting it."
            )
        now = datetime.now(UTC)
        agent.deleted_at = now
        agent.status = AgentStatus.PAUSED
        for payout in await active_addresses(self.db, agent.id):
            payout.replaced_at = now
        await self.index_service.remove(agent.id)
        await self.db.flush()

    async def refresh_capabilities(self, owner: User, agent_id: uuid.UUID) -> dict[str, Any]:
        """Fetch GET /capabilities again, check it as at verify (accepted chains, funding
        against the tier) and sync the actions (FE-22, D-63). The status doesn't change.
        Returns what changed: `{added, changed: [{name, fields}], removed}`."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        before = {a.name: _action_snapshot(a) for a in agent.actions if a.is_active}
        document = await self.validator.fetch_capabilities(
            agent.base_url, agent.orchestrator_api_key
        )
        await self.apply_capabilities(agent, document)
        if agent.status == AgentStatus.ACTIVE:
            await self.index_service.sync_status(agent)
        refreshed = await self._get_agent_with_actions(agent.id)
        assert refreshed is not None
        await self.db.refresh(refreshed, ["actions"])
        after = {a.name: _action_snapshot(a) for a in refreshed.actions if a.is_active}
        changed = [
            {
                "name": name,
                "fields": sorted(k for k in after[name] if after[name][k] != before[name].get(k)),
            }
            for name in sorted(before.keys() & after.keys())
            if after[name] != before[name]
        ]
        return {
            "added": sorted(after.keys() - before.keys()),
            "changed": changed,
            "removed": sorted(before.keys() - after.keys()),
        }

    async def verify_agent(self, owner: User, agent_id: uuid.UUID) -> Agent:
        """Run the full onboarding check with the listing's key; DRAFT → PENDING on success."""
        agent = await self.get_agent(agent_id)
        self._ensure_owner(agent, owner)
        if agent.status != AgentStatus.DRAFT:
            raise AgentStateError("Only DRAFT agents can be verified.")

        await self.ensure_payable(agent.id)
        verification = await self.validator.verify(agent.base_url, agent.orchestrator_api_key)
        await self.apply_capabilities(agent, verification.capabilities)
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

    async def apply_capabilities(self, agent: Agent, document: dict[str, Any]) -> None:
        """Validate capabilities v2 against the payout chains and the agent's tier (a
        funded action needs LEVEL_2+, within its cap), and store its actions."""
        try:
            capabilities = parse_capabilities(document)
            payout_chains = {p.chain for p in await active_addresses(self.db, agent.id)}
            check_accepted_payment(capabilities, payout_chains)
            check_funding(
                capabilities, agent.tier, await TierPolicy(self.db).principal_cap(agent.tier)
            )
        except CapabilitiesError as exc:
            raise AgentValidationError(str(exc)) from exc
        await sync_actions(self.db, agent, capabilities)

    async def ensure_payable(self, agent_id: uuid.UUID) -> None:
        """Recheck the agent's payout addresses; raise unless one is READY on an enabled chain.

        The error names each address and what to fix (C-2: checked at verify).
        """
        addresses = await active_addresses(self.db, agent_id)
        for payout in addresses:
            await check_readiness(self.db, payout)
        if await payable_chains(self.db, agent_id):
            return
        if not addresses:
            raise AgentPayoutAddressError(
                "Add a payout address on an enabled chain ("
                + ", ".join(c.value for c in enabled_chains())
                + ") before verifying."
            )
        problems = "; ".join(
            f"{p.chain.value} {p.token} {p.address}: {p.readiness_detail}" for p in addresses
        )
        raise AgentPayoutAddressError(f"No payout address can receive payments yet. {problems}")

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
            select(Agent)
            .where(Agent.id == agent_id, Agent.deleted_at.is_(None))
            .options(selectinload(Agent.actions))
        )
        return result.scalar_one_or_none()

    async def _ensure_unique_listing(self, *, slug: str, base_url: str) -> None:
        clash = await self.db.scalar(
            select(Agent.id).where((Agent.slug == slug) | self._same_endpoint(base_url)).limit(1)
        )
        if clash is not None:
            raise AgentConflictError("An agent with this slug or base URL already exists.")

    async def _ensure_unique_base_url(self, base_url: str, *, agent_id: uuid.UUID) -> None:
        clash = await self.db.scalar(
            select(Agent.id).where(self._same_endpoint(base_url), Agent.id != agent_id).limit(1)
        )
        if clash is not None:
            raise AgentConflictError("Another agent is already listed at this base URL.")

    @staticmethod
    def _same_endpoint(base_url: str) -> ColumnElement[bool]:
        """Listings at the same endpoint however it's spelled (host case, default port,
        loopback alias)."""
        return func.lower(Agent.base_url).in_(equivalent_base_urls(base_url))

    async def _check_categories(self, chosen: list[str], *, keep: list[str] | None = None) -> None:
        """Only configured categories (`marketplace.categories`), plus ones the agent
        already has: a removed category isn't offered, but agents keep it."""
        configured: list[str] = await platform_settings.get(self.db, MARKETPLACE_CATEGORIES)
        allowed = set(configured) | set(keep or [])
        unknown = [c for c in chosen if c not in allowed]
        if unknown:
            raise AgentValidationError(
                f"Unknown categor{'y' if len(unknown) == 1 else 'ies'}: {', '.join(unknown)}. "
                "Choose from the marketplace's categories."
            )

    def _ensure_owner(self, agent: Agent, owner: User) -> None:
        if agent.owner_id != owner.id:
            raise AgentOwnershipError("Only the agent owner can perform this action.")


def _action_snapshot(action: AgentAction) -> dict[str, Any]:
    """What an action's refresh can change (to report the diff)."""
    return {
        "description": action.description,
        "pricing": action.pricing,
        "acceptedPayment": action.accepted_payment,
        "maxDurationMinutes": action.max_duration_minutes,
        "funding": action.funding,
        "inputSchema": action.input_schema,
        "outputSchema": action.output_schema,
    }
