"""Agent tiers and principal caps (D-47, Phase 10).

Every agent has a tier. `LEVEL_1` (the default) can't offer funded services: its
principal cap is 0. From `LEVEL_2` the cap is

    cap(tier) = tier_cap.overrides[tier]                        if pinned
              = tier_cap.base × (1 + tier_cap.step_pct/100)^(level − 2)   otherwise

in USDC, rounded down to 6 decimals. Example with base 500 and step 50: LEVEL_2 500,
LEVEL_3 750, LEVEL_4 1125 (or its override).

Every input is a platform setting, so reads come from the settings cache in Redis,
and an admin's edit clears it: the next invoice sees the new cap. The same goes
for the platform fee per tier (`fees.platform_fee_bps_by_tier`, else the global
`fees.platform_fee_bps`).

Only FINANCE or SUPERADMIN change a tier (D-60); the route audits it and the owner
gets `tier_changed`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.deps import ensure_role
from app.core.config import settings
from app.core.platform_settings import (
    FEES_PLATFORM_FEE_BPS,
    FEES_PLATFORM_FEE_BPS_BY_TIER,
    PRINCIPAL_CAP_PER_USER_PER_DAY,
    TIER_CAP_BASE,
    TIER_CAP_OVERRIDES,
    TIER_CAP_STEP_PCT,
    platform_settings,
)
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent, AgentAction, AgentTier
from app.notifications.sender import NotificationSender
from app.sessions.errors import NotFoundError

CAP_QUANTUM = Decimal("0.000001")  # USDC's smallest unit on the 6-decimal chains
FUNDED_FROM = 2  # LEVEL_2 is the first tier that may take principal


def allows_funding(tier: AgentTier) -> bool:
    """LEVEL_2 and above may offer funded services."""
    return tier.level >= FUNDED_FROM


def formula_cap(base: Decimal, step_pct: Decimal, level: int) -> Decimal:
    """`base × (1 + step_pct/100)^(level − 2)` for level ≥ 2, else 0 (rounded down)."""
    if level < FUNDED_FROM:
        return Decimal(0)
    cap = base * (1 + step_pct / 100) ** (level - FUNDED_FROM)
    return cap.quantize(CAP_QUANTUM, rounding=ROUND_DOWN)


def display(amount: Decimal) -> str:
    """A USDC amount without trailing zeros ("750", "1125.5")."""
    text = format(amount.normalize(), "f")
    return text


@dataclass(frozen=True)
class TierCap:
    """One row of the tier table (admin screen, search)."""

    tier: AgentTier
    principal_cap: Decimal
    overridden: bool
    platform_fee_bps: int


class TierPolicy:
    """The effective cap and fee rate of a tier, from the platform settings."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def principal_cap(self, tier: AgentTier) -> Decimal:
        """The most principal one job of an agent at this tier may take, in USDC."""
        return (await self._cap(tier))[0]

    async def _cap(self, tier: AgentTier) -> tuple[Decimal, bool]:
        if not allows_funding(tier):
            return Decimal(0), False
        overrides = await platform_settings.get(self.db, TIER_CAP_OVERRIDES)
        if tier.value in overrides:
            return Decimal(overrides[tier.value]), True
        base: str = await platform_settings.get(self.db, TIER_CAP_BASE)
        step: str = await platform_settings.get(self.db, TIER_CAP_STEP_PCT)
        return formula_cap(Decimal(base), Decimal(step), tier.level), False

    async def platform_fee_bps(self, tier: AgentTier) -> int:
        """The service-fee rate for agents at this tier."""
        by_tier = await platform_settings.get(self.db, FEES_PLATFORM_FEE_BPS_BY_TIER)
        if tier.value in by_tier:
            return int(by_tier[tier.value])
        return await platform_settings.get(self.db, FEES_PLATFORM_FEE_BPS)

    async def per_user_per_day(self) -> Decimal:
        """The most principal one user may fund per UTC day, in USDC."""
        limit: str = await platform_settings.get(self.db, PRINCIPAL_CAP_PER_USER_PER_DAY)
        return Decimal(limit)

    async def table(self) -> list[TierCap]:
        """Every tier with its effective cap and fee rate."""
        rows = []
        for tier in AgentTier:
            cap, overridden = await self._cap(tier)
            rows.append(TierCap(tier, cap, overridden, await self.platform_fee_bps(tier)))
        return rows


def serialize_tier_cap(row: TierCap) -> dict[str, object]:
    """A tier row for the API."""
    return {
        "tier": row.tier.value,
        "fundedServices": allows_funding(row.tier),
        "principalCap": display(row.principal_cap),
        "overridden": row.overridden,
        "platformFeeBps": row.platform_fee_bps,
    }


class FundingSummary(TypedDict):
    """An agent's funded-services facts for search and detail."""

    tier: str
    funded: bool
    principal_cap: str | None


async def funding_summary(
    db: AsyncSession, tier: AgentTier, actions: Iterable[AgentAction]
) -> FundingSummary:
    """What search and agent detail show: the tier, whether any active action takes
    principal (and the tier allows it), and the effective cap (None below LEVEL_2)."""
    funded = any(a.is_active and a.funding for a in actions)
    cap = await TierPolicy(db).principal_cap(tier)
    return {
        "tier": tier.value,
        "funded": funded and allows_funding(tier),
        "principal_cap": display(cap) if allows_funding(tier) else None,
    }


def dashboard_url(agent_id: uuid.UUID) -> str:
    """The owner's page of an agent."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/agent-dashboard/agents/{agent_id}"


async def change_tier(
    db: AsyncSession, agent_id: uuid.UUID, tier: AgentTier, admin: AdminUser, *, reason: str
) -> tuple[Agent, AgentTier]:
    """Promote or demote an agent (FINANCE or SUPERADMIN); returns it and its old tier.

    A demotion takes effect on the next invoice: open invoices keep their snapshot,
    and the capabilities aren't touched (the cap is re-checked per invoice).
    """
    ensure_role(admin, AdminRole.FINANCE, AdminRole.SUPERADMIN)
    agent = await db.get(Agent, agent_id, with_for_update=True, populate_existing=True)
    if agent is None:
        raise NotFoundError("Agent not found.")
    before = agent.tier
    if before == tier:
        return agent, before
    agent.tier = tier
    await db.flush()
    cap = await TierPolicy(db).principal_cap(tier)
    NotificationSender(db).tier_changed(
        agent.owner_id,
        agent_id=agent.id,
        agent_name=agent.name,
        old_tier=before.value,
        new_tier=tier.value,
        funded=allows_funding(tier),
        principal_cap=display(cap),
        reason=reason,
        dashboard_url=dashboard_url(agent.id),
    )
    return agent, before


__all__ = [
    "CAP_QUANTUM",
    "FundingSummary",
    "TierCap",
    "TierPolicy",
    "allows_funding",
    "change_tier",
    "display",
    "formula_cap",
    "funding_summary",
    "serialize_tier_cap",
]
