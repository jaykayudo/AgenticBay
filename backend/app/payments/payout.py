"""Agents' external payout addresses and payable chains (D-36, D-37, D-45, C-2).

An owner adds one address per chain and token; replacing keeps the old row with
`replaced_at`. Readiness says whether the address can receive the token now
(gateway `check_can_receive`); every check is kept in `payout_readiness_checks`.
We never hold a key for these addresses and need no proof of ownership.

`payable_chains(agent) = enabled chains ∩ chains with an active READY address`.
Search and connect use it; verify needs at least one.

An active address becoming READY (added, replaced or rechecked) writes
`payout_address.ready`: payouts HELD for that agent, chain and token resume
(Phase 9, D-45).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import AgentPayoutAddress, PayoutReadinessCheck
from app.outbox import OutboxWriter
from app.payments.core.addresses import AddressFormatError
from app.payments.core.enums import Chain, ReadinessStatus, TokenSymbol
from app.payments.core.types import Readiness, not_ready
from app.payments.registry import ChainUnavailableError, enabled_chains, get_gateway

PAYOUT_ADDRESS_READY = "payout_address.ready"


class PayoutAddressError(ValueError):
    """The address is malformed, for a chain that isn't enabled, or not the owner's."""


async def active_addresses(db: AsyncSession, agent_id: uuid.UUID) -> list[AgentPayoutAddress]:
    """The agent's current addresses (one per chain and token)."""
    rows = await db.scalars(
        select(AgentPayoutAddress)
        .where(AgentPayoutAddress.agent_id == agent_id, AgentPayoutAddress.replaced_at.is_(None))
        .order_by(AgentPayoutAddress.chain, AgentPayoutAddress.token)
    )
    return list(rows)


async def address_history(db: AsyncSession, agent_id: uuid.UUID) -> list[AgentPayoutAddress]:
    """Every address the agent ever had, newest first."""
    rows = await db.scalars(
        select(AgentPayoutAddress)
        .where(AgentPayoutAddress.agent_id == agent_id)
        .order_by(AgentPayoutAddress.created_at.desc())
    )
    return list(rows)


async def readiness_history(
    db: AsyncSession, payout_address_id: uuid.UUID
) -> list[PayoutReadinessCheck]:
    """Every readiness check of an address, newest first."""
    rows = await db.scalars(
        select(PayoutReadinessCheck)
        .where(PayoutReadinessCheck.payout_address_id == payout_address_id)
        .order_by(PayoutReadinessCheck.checked_at.desc())
    )
    return list(rows)


async def check_readiness(db: AsyncSession, payout: AgentPayoutAddress) -> Readiness:
    """Run the chain's readiness check, store it on the row and in the history."""
    try:
        gateway = get_gateway(payout.chain)
        token = gateway.config.token(payout.token)
        readiness = await gateway.addresses.check_can_receive(db, payout.address, token)
    except ChainUnavailableError:
        readiness = not_ready(f"{payout.chain} isn't enabled in this deployment.")
    now = datetime.now(UTC)
    became_ready = (
        readiness.status == ReadinessStatus.READY
        and payout.readiness_status != ReadinessStatus.READY
    )
    payout.readiness_status = readiness.status
    payout.readiness_detail = readiness.detail
    payout.readiness_checked_at = now
    db.add(
        PayoutReadinessCheck(
            payout_address_id=payout.id, status=readiness.status, detail=readiness.detail
        )
    )
    await db.flush()
    if became_ready and payout.replaced_at is None:
        OutboxWriter.add(
            db,
            PAYOUT_ADDRESS_READY,
            aggregate_type="agent",
            aggregate_id=payout.agent_id,
            payload={
                "agent_id": str(payout.agent_id),
                "chain": payout.chain.value,
                "token": payout.token,
                "payout_address_id": str(payout.id),
            },
        )
    return readiness


async def add_address(
    db: AsyncSession,
    agent_id: uuid.UUID,
    *,
    chain: Chain | str,
    token: str = TokenSymbol.USDC.value,
    address: str,
    generated_in_browser: bool = False,
    user_id: uuid.UUID | None = None,
) -> AgentPayoutAddress:
    """Set the agent's address for a chain and token (replacing any current one), then check it."""
    try:
        chain = Chain(str(chain).upper())
    except ValueError as exc:
        raise PayoutAddressError(f"Unknown chain {chain!r}.") from exc
    if chain not in enabled_chains():
        raise PayoutAddressError(f"{chain} isn't enabled in this deployment.")
    gateway = get_gateway(chain)
    symbol = token.upper()
    if symbol not in {t.symbol.value for t in gateway.config.payment_tokens}:
        raise PayoutAddressError(f"{symbol} is not a payment token on {chain}.")
    try:
        normalized = gateway.addresses.validate(address)
    except AddressFormatError as exc:
        raise PayoutAddressError(f"{chain} address {address!r}: {exc}") from exc

    now = datetime.now(UTC)
    for current in await active_addresses(db, agent_id):
        if current.chain == chain and current.token == symbol:
            current.replaced_at = now
    await db.flush()
    payout = AgentPayoutAddress(
        agent_id=agent_id,
        chain=chain,
        token=symbol,
        address=normalized,
        generated_in_browser=generated_in_browser,
        created_by_user_id=user_id,
        readiness_status=ReadinessStatus.NOT_READY,
    )
    db.add(payout)
    await db.flush()
    await check_readiness(db, payout)
    return payout


async def owned_address(
    db: AsyncSession, agent_id: uuid.UUID, payout_id: uuid.UUID
) -> AgentPayoutAddress:
    """An active address of this agent, or PayoutAddressError."""
    payout = await db.get(AgentPayoutAddress, payout_id)
    if payout is None or payout.agent_id != agent_id or payout.replaced_at is not None:
        raise PayoutAddressError("Payout address not found.")
    return payout


async def replace_address(
    db: AsyncSession,
    agent_id: uuid.UUID,
    payout_id: uuid.UUID,
    *,
    address: str,
    generated_in_browser: bool = False,
    user_id: uuid.UUID | None = None,
) -> AgentPayoutAddress:
    """A new address for the same chain and token; the old row stays as history."""
    current = await owned_address(db, agent_id, payout_id)
    return await add_address(
        db,
        agent_id,
        chain=current.chain,
        token=current.token,
        address=address,
        generated_in_browser=generated_in_browser,
        user_id=user_id,
    )


async def remove_address(db: AsyncSession, agent_id: uuid.UUID, payout_id: uuid.UUID) -> None:
    """Retire the address (kept as history)."""
    payout = await owned_address(db, agent_id, payout_id)
    payout.replaced_at = datetime.now(UTC)
    await db.flush()


async def payable_chains(db: AsyncSession, agent_id: uuid.UUID) -> list[Chain]:
    """Enabled chains where the agent has an active READY address (D-45)."""
    enabled = set(enabled_chains())
    return sorted(
        {
            row.chain
            for row in await active_addresses(db, agent_id)
            if row.readiness_status == ReadinessStatus.READY and row.chain in enabled
        },
        key=lambda c: c.value,
    )


async def buyable_chains(db: AsyncSession, agent_id: uuid.UUID) -> list[Chain]:
    """The agent's payable chains that also have a network fee set: what buyers are
    offered (search, CONNECT, payment options). Invoices are refused on the others."""
    from app.payments.network_fees import chains_with_network_fee  # noqa: PLC0415

    with_fee = set(await chains_with_network_fee(db))
    return [chain for chain in await payable_chains(db, agent_id) if chain in with_fee]


async def payout_address_for(
    db: AsyncSession, agent_id: uuid.UUID, chain: Chain, token: str = TokenSymbol.USDC.value
) -> AgentPayoutAddress | None:
    """The agent's active READY address for a chain and token."""
    row: AgentPayoutAddress | None = await db.scalar(
        select(AgentPayoutAddress).where(
            AgentPayoutAddress.agent_id == agent_id,
            AgentPayoutAddress.chain == chain,
            AgentPayoutAddress.token == token,
            AgentPayoutAddress.replaced_at.is_(None),
            AgentPayoutAddress.readiness_status == ReadinessStatus.READY,
        )
    )
    return row


async def current_address(
    db: AsyncSession, agent_id: uuid.UUID, chain: Chain, token: str = TokenSymbol.USDC.value
) -> AgentPayoutAddress | None:
    """The agent's active address for a chain and token, ready or not."""
    row: AgentPayoutAddress | None = await db.scalar(
        select(AgentPayoutAddress).where(
            AgentPayoutAddress.agent_id == agent_id,
            AgentPayoutAddress.chain == chain,
            AgentPayoutAddress.token == token,
            AgentPayoutAddress.replaced_at.is_(None),
        )
    )
    return row


def serialize_payout_address(payout: AgentPayoutAddress) -> dict[str, object]:
    """A payout address for API responses."""
    return {
        "id": str(payout.id),
        "chain": payout.chain.value,
        "token": payout.token,
        "address": payout.address,
        "readinessStatus": payout.readiness_status.value,
        "readinessDetail": payout.readiness_detail,
        "readinessCheckedAt": payout.readiness_checked_at,
        "generatedInBrowser": payout.generated_in_browser,
        "createdAt": payout.created_at,
        "replacedAt": payout.replaced_at,
    }
