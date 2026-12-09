"""LedgerService: the only code that writes ledger rows (D-15, D-43).

`post()` records one balanced transaction: its entries sum to zero and all have
its chain and token (Postgres triggers check both again at commit). It is
idempotent on `idempotency_key`. Status moves through the guarded transition
helper; when a transaction becomes CONFIRMED, the same database transaction adds
its entries to the accounts' cached `balance_base` (REVERSED takes them off again).

Accounts are created on first sight. Balances mean something only for CUSTODIAL
accounts; an EXTERNAL account only shows the transfers that involve us.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sql import insert_ignore
from app.core.transitions import StateMachine, transition
from app.models.ledger import (
    LedgerAccount,
    LedgerAccountKind,
    LedgerDirection,
    LedgerEntry,
    LedgerTransaction,
    LedgerTxStatus,
    LedgerTxType,
)
from app.models.payments import AMOUNT
from app.payments.core.enums import Chain

logger = logging.getLogger(__name__)

S = LedgerTxStatus
LEDGER_MACHINE: StateMachine[LedgerTxStatus] = StateMachine(
    "ledger_transaction",
    {
        S.PENDING: {S.SUBMITTED, S.CONFIRMED, S.FAILED},
        S.SUBMITTED: {S.CONFIRMED, S.FAILED},
        S.CONFIRMED: {S.REVERSED},
    },
)


class LedgerError(ValueError):
    """The transaction is malformed (unbalanced, mixed chains, a reused key)."""


@dataclass(frozen=True)
class Posting:
    """One entry to write: an account and a signed amount in base units."""

    account: LedgerAccount
    amount_base: int


def invoice_sub_ref(invoice_id: uuid.UUID) -> str:
    """The escrow sub-account of one invoice."""
    return f"invoice:{invoice_id}"


UNMATCHED_SUB_REF = "unmatched"  # deposits no invoice claims, until an admin attaches them


async def account(
    db: AsyncSession,
    *,
    chain: Chain,
    token: str,
    address: str,
    kind: LedgerAccountKind,
    sub_ref: str = "",
    custody_wallet_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    invoice_id: uuid.UUID | None = None,
) -> LedgerAccount:
    """The account for (chain, token, address, sub_ref), created on first sight."""
    await insert_ignore(
        db,
        LedgerAccount,
        {
            "id": uuid.uuid4(),
            "chain": chain,
            "token": token,
            "address": address,
            "sub_ref": sub_ref,
            "kind": kind,
            "custody_wallet_id": custody_wallet_id,
            "user_id": user_id,
            "agent_id": agent_id,
            "invoice_id": invoice_id,
            "balance_base": Decimal(0),
        },
        conflict=["chain", "token", "address", "sub_ref"],
    )
    found = await db.scalar(
        select(LedgerAccount).where(
            LedgerAccount.chain == chain,
            LedgerAccount.token == token,
            LedgerAccount.address == address,
            LedgerAccount.sub_ref == sub_ref,
        )
    )
    assert found is not None
    return found


class LedgerService:
    """Posting and confirming ledger transactions in the caller's database transaction."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def post(
        self,
        type: LedgerTxType,
        *,
        chain: Chain,
        token: str,
        postings: Sequence[Posting],
        idempotency_key: str,
        status: LedgerTxStatus = LedgerTxStatus.CONFIRMED,
        direction: LedgerDirection = LedgerDirection.INTERNAL,
        invoice_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
        deposit_id: uuid.UUID | None = None,
        tx_hash: str | None = None,
        event_index: int | None = None,
        explorer_url: str | None = None,
        provider_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LedgerTransaction:
        """Write one balanced transaction; the existing one if the key was used for it."""
        existing = await self.db.scalar(
            select(LedgerTransaction).where(LedgerTransaction.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if existing.type != type:
                raise LedgerError(f"idempotency key {idempotency_key} was used for {existing.type}")
            return existing
        self._check(chain, token, postings)
        now = datetime.now(UTC)
        tx = LedgerTransaction(
            id=uuid.uuid4(),
            type=type,
            chain=chain,
            token=token,
            status=status,
            direction_hint=direction,
            invoice_id=invoice_id,
            job_id=job_id,
            deposit_id=deposit_id,
            idempotency_key=idempotency_key,
            tx_hash=tx_hash,
            event_index=event_index,
            explorer_url=explorer_url,
            provider_ref=provider_ref,
            created_at=now,
            confirmed_at=now if status == LedgerTxStatus.CONFIRMED else None,
            tx_metadata=metadata or {},
        )
        self.db.add(tx)
        await self.db.flush()
        for posting in postings:
            self.db.add(
                LedgerEntry(
                    id=uuid.uuid4(),
                    transaction_id=tx.id,
                    account_id=posting.account.id,
                    amount_base=Decimal(posting.amount_base),
                )
            )
        await self.db.flush()
        if status == LedgerTxStatus.CONFIRMED:
            await self._apply(tx.id, sign=1)
        return tx

    @staticmethod
    def _check(chain: Chain, token: str, postings: Sequence[Posting]) -> None:
        if len(postings) < 2:
            raise LedgerError("a ledger transaction needs at least two entries")
        for posting in postings:
            if not isinstance(posting.amount_base, int) or isinstance(posting.amount_base, bool):
                raise LedgerError("ledger amounts are integers in base units")
            if posting.amount_base == 0:
                raise LedgerError("a ledger entry can't be zero")
            if posting.account.chain != chain or posting.account.token != token:
                raise LedgerError(
                    f"entry on {posting.account.chain}/{posting.account.token} in a "
                    f"{chain}/{token} transaction"
                )
        if sum(p.amount_base for p in postings) != 0:
            raise LedgerError("ledger entries must sum to zero")

    async def set_status(self, tx_id: uuid.UUID, target: LedgerTxStatus) -> bool:
        """Move the transaction (guarded); confirming applies its entries to balances."""
        values: dict[str, Any] = {}
        if target == LedgerTxStatus.CONFIRMED:
            values["confirmed_at"] = datetime.now(UTC)
        moved = await transition(
            self.db, LedgerTransaction, tx_id, target, machine=LEDGER_MACHINE, values=values
        )
        if moved and target == LedgerTxStatus.CONFIRMED:
            await self._apply(tx_id, sign=1)
        elif moved and target == LedgerTxStatus.REVERSED:
            await self._apply(tx_id, sign=-1)
        return moved

    async def _apply(self, tx_id: uuid.UUID, *, sign: int) -> None:
        rows = (
            await self.db.execute(
                select(LedgerEntry.account_id, LedgerEntry.amount_base).where(
                    LedgerEntry.transaction_id == tx_id
                )
            )
        ).all()
        totals: dict[uuid.UUID, int] = defaultdict(int)
        for account_id, amount in rows:
            totals[account_id] += int(amount)
        for account_id, amount in sorted(totals.items()):
            await self.db.execute(
                update(LedgerAccount)
                .where(LedgerAccount.id == account_id)
                # Bound as NUMERIC: a bare int binds as BIGINT and overflows on 18-decimal
                # native amounts (Arc gas: 1000 USDC is 10**21 base units).
                .values(
                    balance_base=LedgerAccount.balance_base
                    + literal(Decimal(sign * amount), AMOUNT)
                )
                .execution_options(synchronize_session=False)
            )

    async def retarget(self, tx_id: uuid.UUID, to: LedgerAccount) -> None:
        """Point a not-yet-confirmed transaction's one credit at another account.

        For a held payout or refund that waited for an address: the money hasn't
        moved, so the destination entry may still change (same chain and token).
        """
        tx = await self.db.get(LedgerTransaction, tx_id, populate_existing=True)
        if tx is None or tx.status not in (LedgerTxStatus.PENDING, LedgerTxStatus.SUBMITTED):
            raise LedgerError("only a pending transaction can change its destination")
        if to.chain != tx.chain or to.token != tx.token:
            raise LedgerError("the new destination is on another chain or token")
        credits = list(
            await self.db.scalars(
                select(LedgerEntry).where(
                    LedgerEntry.transaction_id == tx_id, LedgerEntry.amount_base > 0
                )
            )
        )
        if len(credits) != 1:
            raise LedgerError("only a transaction with one credit can change its destination")
        credits[0].account_id = to.id
        await self.db.flush()

    async def balance(self, account_id: uuid.UUID) -> int:
        """The account's balance: the sum of its CONFIRMED entries."""
        total = await self.db.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount_base), 0))
            .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
            .where(
                LedgerEntry.account_id == account_id,
                LedgerTransaction.status == LedgerTxStatus.CONFIRMED,
            )
        )
        return int(total or 0)


async def pending_out(db: AsyncSession, account_id: uuid.UUID) -> int:
    """Money promised out of the account by transactions not confirmed yet."""
    total = await db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_base), 0))
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.amount_base < 0,
            LedgerTransaction.status.in_((LedgerTxStatus.PENDING, LedgerTxStatus.SUBMITTED)),
        )
    )
    return -int(total or 0)


async def confirmed_balance(db: AsyncSession, account_id: uuid.UUID) -> int:
    """The account's cached balance, read fresh."""
    value = await db.scalar(
        select(LedgerAccount.balance_base).where(LedgerAccount.id == account_id)
    )
    return int(value or 0)


async def available(db: AsyncSession, account_id: uuid.UUID) -> int:
    """Confirmed balance minus what's already on its way out."""
    return await confirmed_balance(db, account_id) - await pending_out(db, account_id)


@dataclass(frozen=True)
class BalanceMismatch:
    """A cached balance that didn't match its entries (and was corrected)."""

    account_id: uuid.UUID
    cached: int
    actual: int


async def recompute_balances(db: AsyncSession) -> list[BalanceMismatch]:
    """Check every cached balance against its CONFIRMED entries; fix and report drift."""
    rows = (
        await db.execute(
            select(LedgerEntry.account_id, func.sum(LedgerEntry.amount_base))
            .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
            .where(LedgerTransaction.status == LedgerTxStatus.CONFIRMED)
            .group_by(LedgerEntry.account_id)
        )
    ).all()
    sums: dict[uuid.UUID, int] = {account_id: int(total or 0) for account_id, total in rows}
    mismatches = []
    for account_row in await db.scalars(
        select(LedgerAccount).execution_options(populate_existing=True)
    ):
        actual = sums.get(account_row.id, 0)
        cached = int(account_row.balance_base)
        if actual != cached:
            mismatches.append(BalanceMismatch(account_row.id, cached, actual))
            account_row.balance_base = Decimal(actual)
            logger.error(
                "Ledger balance drift on %s: cached %s, entries %s", account_row.id, cached, actual
            )
    await db.flush()
    return mismatches


__all__ = [
    "LEDGER_MACHINE",
    "UNMATCHED_SUB_REF",
    "BalanceMismatch",
    "LedgerError",
    "LedgerService",
    "Posting",
    "account",
    "available",
    "confirmed_balance",
    "invoice_sub_ref",
    "pending_out",
    "recompute_balances",
]
