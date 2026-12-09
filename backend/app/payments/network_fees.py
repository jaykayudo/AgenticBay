"""Network fees per chain and token (D-46), read through a Redis cache.

The fee is what an invoice reserves for the gas of releasing or refunding it. It
is snapshotted on each invoice item, so changing it never affects existing
invoices. `invoice.min_amount` must stay above it (checked when either changes).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.platform_settings import INVOICE_MIN_AMOUNT, platform_settings
from app.core.redis import get_redis
from app.models.ledger import (
    LedgerAccount,
    LedgerAccountKind,
    LedgerEntry,
    LedgerTransaction,
    LedgerTxStatus,
    LedgerTxType,
)
from app.models.network_fees import NetworkFee, NetworkFeeHistory
from app.payments.core.enums import Chain
from app.payments.registry import enabled_chains

logger = logging.getLogger(__name__)

_CACHE_PREFIX = "network_fee"


class NetworkFeeError(ValueError):
    """The fee or minimum would leave an invoice unable to pay its own gas."""


def _cache_key(chain: Chain, token: str) -> str:
    return f"{_CACHE_PREFIX}:{chain.value}:{token}"


_UNSET = "unset"  # cached marker: no active fee for this chain and token


async def network_fee_base(db: AsyncSession, chain: Chain, token: str) -> int | None:
    """The active network fee in base units, or None when none is set (no invoices then)."""
    key = _cache_key(chain, token)
    try:
        cached = await (await get_redis()).get(key)
    except RedisError:
        cached = None
    if cached is not None:
        text = cached.decode() if isinstance(cached, bytes) else str(cached)
        return None if text == _UNSET else int(text)
    row = await db.scalar(
        select(NetworkFee).where(NetworkFee.chain == chain, NetworkFee.token == token)
    )
    value = int(row.amount_base) if row is not None and row.is_active else None
    try:
        await (await get_redis()).set(
            key,
            _UNSET if value is None else str(value),
            ex=settings.PLATFORM_SETTINGS_CACHE_SECONDS,
        )
    except RedisError:
        logger.warning("Network fee cache write failed for %s", key)
    return value


async def chains_with_network_fee(db: AsyncSession, token: str = "USDC") -> list[Chain]:
    """Enabled chains with an active network fee for `token`: the only ones invoices can
    be issued on, so the only ones offered to buyers."""
    rows = await db.scalars(
        select(NetworkFee.chain).where(NetworkFee.token == token, NetworkFee.is_active.is_(True))
    )
    with_fee = set(rows)
    return [chain for chain in enabled_chains() if chain in with_fee]


async def invalidate(chain: Chain, token: str) -> None:
    """Drop the cached fee so the next read sees the database."""
    try:
        await (await get_redis()).delete(_cache_key(chain, token))
    except RedisError:
        logger.warning("Network fee cache clear failed for %s/%s", chain, token)


async def active_fees(db: AsyncSession) -> dict[tuple[str, str], int]:
    """{(chain, token): fee} for active fees."""
    rows = await db.scalars(select(NetworkFee).where(NetworkFee.is_active.is_(True)))
    return {(r.chain.value, r.token): int(r.amount_base) for r in rows}


def check_minimums(minimums: dict[str, dict[str, str]], fees: dict[tuple[str, str], int]) -> None:
    """Every configured minimum must exceed that chain and token's network fee."""
    for (chain, token), fee in fees.items():
        minimum = (minimums.get(chain) or {}).get(token)
        if minimum is not None and int(minimum) <= fee:
            raise NetworkFeeError(
                f"invoice.min_amount for {chain}/{token} ({minimum}) must be greater than "
                f"its network fee ({fee})."
            )


async def set_network_fee(
    db: AsyncSession,
    *,
    chain: Chain,
    token: str,
    amount_base: int,
    is_active: bool = True,
    by: uuid.UUID | None,
    reason: str | None,
) -> NetworkFee:
    """Create or change a fee, with history; the caller commits, then `invalidate`s."""
    if amount_base < 0:
        raise NetworkFeeError("A network fee can't be negative.")
    fees = await active_fees(db)
    if is_active:
        fees[(chain.value, token)] = amount_base
    else:
        fees.pop((chain.value, token), None)
    check_minimums(await platform_settings.get(db, INVOICE_MIN_AMOUNT), fees)
    row = await db.scalar(
        select(NetworkFee)
        .where(NetworkFee.chain == chain, NetworkFee.token == token)
        .with_for_update()
    )
    old = None
    if row is None:
        row = NetworkFee(
            id=uuid.uuid4(),
            chain=chain,
            token=token,
            amount_base=Decimal(amount_base),
            is_active=is_active,
            updated_by=by,
        )
        db.add(row)
    else:
        old = int(row.amount_base) if row.is_active else None
        row.amount_base = Decimal(amount_base)
        row.is_active = is_active
        row.updated_by = by
        row.updated_at = datetime.now(UTC)
    await db.flush()
    db.add(
        NetworkFeeHistory(
            id=uuid.uuid4(),
            network_fee_id=row.id,
            old_amount_base=None if old is None else Decimal(old),
            new_amount_base=Decimal(amount_base) if is_active else None,
            changed_by=by,
            reason=reason,
        )
    )
    await db.flush()
    return row


async def average_gas_30d(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """{chain: {"token", "averageBase", "count"}}: actual gas from GAS transactions (Phase 8)."""
    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        await db.execute(
            select(
                LedgerTransaction.chain,
                LedgerTransaction.token,
                func.avg(LedgerEntry.amount_base),
                func.count(LedgerEntry.id),
            )
            .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
            .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
            .where(
                LedgerTransaction.type == LedgerTxType.GAS,
                LedgerTransaction.status == LedgerTxStatus.CONFIRMED,
                LedgerTransaction.created_at >= since,
                LedgerAccount.kind == LedgerAccountKind.NETWORK,
            )
            .group_by(LedgerTransaction.chain, LedgerTransaction.token)
        )
    ).all()
    return {
        str(chain.value if isinstance(chain, Chain) else chain): {
            "token": token,
            "averageBase": str(int(Decimal(average))),
            "count": int(count),
        }
        for chain, token, average, count in rows
    }


def serialize_fee(row: NetworkFee) -> dict[str, Any]:
    """A fee for the admin API (amounts as base-unit strings)."""
    return {
        "id": str(row.id),
        "chain": row.chain.value,
        "token": row.token,
        "amountBase": str(int(row.amount_base)),
        "isActive": row.is_active,
        "updatedBy": str(row.updated_by) if row.updated_by else None,
        "updatedAt": row.updated_at,
    }


__all__ = [
    "NetworkFeeError",
    "active_fees",
    "average_gas_30d",
    "check_minimums",
    "invalidate",
    "network_fee_base",
    "serialize_fee",
    "set_network_fee",
]
