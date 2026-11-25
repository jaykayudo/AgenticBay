"""The simulated chain's state: balances, transfers and their confirmation."""

from __future__ import annotations

import os
import random
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_settings import (
    SIM_CONFIRM_DELAY_SECONDS,
    SIM_FAILURE_RATE,
    platform_settings,
)
from app.models.payments import SimBalance, SimTransfer
from app.payments.core.encoding import b58encode
from app.payments.core.enums import Chain, TransferState


class SimulatedChainError(RuntimeError):
    """The simulated chain refused an operation (for example insufficient funds)."""


def new_tx_hash(chain: Chain) -> str:
    """A hash in the chain's usual form."""
    if chain == Chain.SOLANA:
        return b58encode(os.urandom(64))
    if chain == Chain.ARC:
        return "0x" + os.urandom(32).hex()
    return os.urandom(32).hex()


async def balance_row(
    db: AsyncSession, chain: Chain, address: str, token: str, *, create: bool = False
) -> SimBalance | None:
    """The balance row (the token account); created at 0 if asked."""
    row = await db.get(SimBalance, (chain, address, token), with_for_update=True)
    if row is None and create:
        row = SimBalance(chain=chain, address=address, token=token, balance_base=Decimal(0))
        db.add(row)
        await db.flush()
    return row


async def credit(db: AsyncSession, chain: Chain, address: str, token: str, amount: int) -> None:
    """Add to a balance (opening the token account if needed)."""
    row = await balance_row(db, chain, address, token, create=True)
    assert row is not None
    row.balance_base = Decimal(int(row.balance_base) + amount)


async def debit(db: AsyncSession, chain: Chain, address: str, token: str, amount: int) -> None:
    """Take from a balance; SimulatedChainError if it's too small."""
    row = await balance_row(db, chain, address, token)
    held = int(row.balance_base) if row else 0
    if row is None or held < amount:
        raise SimulatedChainError(f"insufficient {token} at {address}: {held} < {amount}")
    row.balance_base = Decimal(held - amount)


# Gas a simulated send costs, in the chain's native token's base units (Arc's native
# token is USDC; the simulated chain keeps one USDC balance, in 6 decimals).
SIM_GAS = {Chain.ARC: 1_000, Chain.SOLANA: 5_000, Chain.STELLAR: 100}


async def confirm_due(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Settle PENDING transfers older than `sim.confirm_delay_seconds`; returns how many.

    A share `sim.failure_rate` fails (the sender gets its money back). A transfer to
    a Stellar account without a USDC trustline fails, as on Stellar.
    """
    current = now or datetime.now(UTC)
    delay = await platform_settings.get(db, SIM_CONFIRM_DELAY_SECONDS)
    failure_rate = await platform_settings.get(db, SIM_FAILURE_RATE)
    due = list(
        await db.scalars(
            select(SimTransfer)
            .where(
                SimTransfer.status == TransferState.PENDING,
                SimTransfer.created_at <= current - timedelta(seconds=delay),
            )
            .order_by(SimTransfer.created_at)
            .with_for_update(skip_locked=True)
        )
    )
    for transfer in due:
        amount = int(transfer.amount_base)
        reason = None
        if failure_rate and random.random() < failure_rate:
            reason = "simulated failure (sim.failure_rate)"
        elif transfer.chain == Chain.STELLAR and transfer.token != "XLM":
            if await balance_row(db, transfer.chain, transfer.to_address, transfer.token) is None:
                reason = f"destination has no {transfer.token} trustline"
        if reason is None:
            await credit(db, transfer.chain, transfer.to_address, transfer.token, amount)
            transfer.status = TransferState.CONFIRMED
            transfer.confirmed_at = current
        else:
            if not transfer.external:
                await credit(db, transfer.chain, transfer.from_address, transfer.token, amount)
                if transfer.fee_base and transfer.fee_token:
                    await credit(
                        db,
                        transfer.chain,
                        transfer.fee_payer_address or transfer.from_address,
                        transfer.fee_token,
                        int(transfer.fee_base),
                    )
            transfer.status = TransferState.FAILED
            transfer.failure_reason = reason
    await db.flush()
    return len(due)


async def record_transfer(
    db: AsyncSession,
    *,
    chain: Chain,
    from_address: str,
    to_address: str,
    to_ref: str,
    token: str,
    amount: int,
    external: bool,
    idempotency_key: str | None = None,
    signature: str | None = None,
    created_by: uuid.UUID | None = None,
    scenario: str | None = None,
    fee: tuple[str, int] | None = None,
    fee_payer_address: str | None = None,
) -> SimTransfer:
    """A PENDING transfer; an internal one debits the sender (and the gas payer) now."""
    if not external:
        await debit(db, chain, from_address, token, amount)
        if fee is not None:
            try:
                await debit(db, chain, fee_payer_address or from_address, fee[0], fee[1])
            except SimulatedChainError as exc:
                raise SimulatedChainError(f"not enough {fee[0]} for gas: {exc}") from exc
    transfer = SimTransfer(
        id=uuid.uuid4(),
        chain=chain,
        from_address=from_address,
        to_address=to_address,
        to_ref=to_ref,
        token=token,
        amount_base=Decimal(amount),
        status=TransferState.PENDING,
        tx_hash=new_tx_hash(chain),
        external=external,
        idempotency_key=idempotency_key,
        signature=signature,
        created_by=created_by,
        scenario=scenario,
        fee_base=Decimal(fee[1]) if fee else None,
        fee_token=fee[0] if fee else None,
        fee_payer_address=fee_payer_address,
        # Set here (not by the database) so block times are exact to the microsecond.
        created_at=datetime.now(UTC),
    )
    db.add(transfer)
    await db.flush()
    return transfer


async def fund(
    db: AsyncSession, chain: Chain, address: str, token: str, amount: int
) -> SimTransfer:
    """A faucet top-up: an external transfer that is final at once (indexers see it)."""
    transfer = await record_transfer(
        db,
        chain=chain,
        from_address=f"faucet:{chain.value.lower()}",
        to_address=address,
        to_ref="",
        token=token,
        amount=amount,
        external=True,
        scenario="faucet",
    )
    await credit(db, chain, address, token, amount)
    transfer.status = TransferState.CONFIRMED
    transfer.confirmed_at = datetime.now(UTC)
    await db.flush()
    return transfer
