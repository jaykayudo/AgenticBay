"""The Stellar indexer (Phase 11, D-51): Horizon payments into watched accounts.

Watched: the shared escrow account, the FEES and GAS accounts and user platform
wallets. For each, Horizon's `/accounts/{id}/payments` is paged from the saved
cursor (`indexer_cursors`, stream key = the account), oldest first, with each
operation's transaction joined in for its memo and ledger.

- USDC from our issuer (payments and path payments) becomes a `chain_deposit`,
  FINAL at once: a payment Horizon shows is in a closed ledger.
- `to_ref` is the muxed id when the payer used the `M…` address, else the memo id
  (a text memo of digits counts too: some exchanges send ids as text, R-09).
- `event_index` is the operation's index within its transaction, so the stream and
  the sweep store the same row.
- An account being created (`create_account`) into a user platform wallet starts
  its activation (the USDC trustline) straight away.

The stream polls every INDEXER_STELLAR_POLL_SECONDS; the sweep is the same pass and
also picks up accounts watched since (a new user wallet starts from its beginning).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.indexers import cursors
from app.indexers.base import Beat, ChainIndexer, DepositWriter
from app.indexers.sink import ObservedDeposit
from app.indexers.watchlist import watched_addresses
from app.models.deposits import DepositConfirmation, DepositSource
from app.models.payments import CustodyWallet
from app.models.user_wallets import UserPlatformWallet
from app.payments.balances import refresh_wallet
from app.payments.core.config import ChainConfig
from app.payments.core.enums import Chain
from app.payments.core.money import MoneyError, parse_amount
from app.payments.providers.stellar.horizon import HorizonClient
from app.payments.registry import chain_config

logger = logging.getLogger(__name__)

PAGE = 200
PAYMENT_TYPES = frozenset({"payment", "path_payment_strict_receive", "path_payment_strict_send"})


def operation_index(operation_id: str) -> int:
    """The operation's index in its transaction (the low 12 bits of its id)."""
    return int(operation_id) & 0xFFF


def deposit_ref(record: dict[str, Any]) -> str | None:
    """The invoice reference: the muxed id, else a numeric memo."""
    if record.get("to_muxed_id"):
        return str(record["to_muxed_id"])
    transaction = record.get("transaction") or {}
    memo, memo_type = transaction.get("memo"), transaction.get("memo_type")
    if memo is None:
        return None
    memo = str(memo).strip()
    if memo_type == "id" or (memo_type == "text" and memo.isdigit()):
        return str(int(memo))
    return None


def observed(
    record: dict[str, Any], config: ChainConfig, source: DepositSource
) -> ObservedDeposit | None:
    """A USDC payment record → a deposit; None for anything else."""
    if record.get("type") not in PAYMENT_TYPES or not record.get("transaction_successful", True):
        return None
    usdc = config.usdc
    if record.get("asset_code") != usdc.symbol.value or record.get("asset_issuer") != usdc.address:
        return None
    try:
        amount = parse_amount(str(record["amount"]), usdc).amount_base
    except (MoneyError, KeyError):
        return None
    transaction = record.get("transaction") or {}
    return ObservedDeposit(
        chain=Chain.STELLAR,
        token=usdc.symbol.value,
        tx_hash=str(record["transaction_hash"]),
        event_index=operation_index(str(record["id"])),
        to_address=str(record["to"]),
        to_ref=deposit_ref(record),
        from_address=str(record.get("from") or record.get("source_account") or ""),
        amount_base=amount,
        block_time=datetime.fromisoformat(str(record["created_at"]).replace("Z", "+00:00")),
        source=source,
        confirmation=DepositConfirmation.FINAL,
        detail={
            "stellar": {
                "muxed_account": record.get("to_muxed"),
                "muxed_id": str(record["to_muxed_id"]) if record.get("to_muxed_id") else None,
                "memo": str(transaction["memo"]) if transaction.get("memo") is not None else None,
                "memo_type": transaction.get("memo_type"),
                "paging_token": str(record["paging_token"]),
                "ledger_seq": transaction.get("ledger"),
                "operation_id": str(record["id"]),
            }
        },
    )


class StellarIndexer(ChainIndexer):
    """Payments into watched Stellar accounts, from Horizon."""

    chain = Chain.STELLAR
    name = "stellar"

    def __init__(
        self, factory: async_sessionmaker[AsyncSession], horizon: HorizonClient | None = None
    ) -> None:
        super().__init__(factory)
        self.config = chain_config(Chain.STELLAR)
        self.horizon = horizon or HorizonClient(
            self.config.endpoints.horizon_url, friendbot_url=self.config.endpoints.friendbot_url
        )
        self.poll_interval = settings.INDEXER_STELLAR_POLL_SECONDS
        self.sweep_interval = settings.INDEXER_STELLAR_SWEEP_SECONDS
        self.stale_after_seconds = settings.INDEXER_STALE_SECONDS

    async def stream(self, writer: DepositWriter, beat: Beat) -> None:
        """Poll every watched account until cancelled."""
        while True:
            await self.poll(writer, DepositSource.STREAM)
            await beat()
            await asyncio.sleep(self.poll_interval)

    async def sweep(self, writer: DepositWriter) -> int:
        """One pass over every watched account from its cursor."""
        return await self.poll(writer, DepositSource.SWEEP)

    async def poll(
        self, writer: DepositWriter, source: DepositSource = DepositSource.STREAM
    ) -> int:
        """Store new payments into watched accounts; returns how many were stored."""
        async with self.factory() as db:
            watched = await watched_addresses(db, Chain.STELLAR)
        stored = 0
        for address in sorted(watched):
            stored += await self._account(writer, address, source)
        return stored

    async def _account(self, writer: DepositWriter, address: str, source: DepositSource) -> int:
        async with self.factory() as db:
            cursor = await cursors.read(db, self.name, address)
        stored = 0
        while True:
            records = await self.horizon.payments(address, cursor=cursor, limit=PAGE)
            if not records:
                break
            for record in records:
                if record.get("type") == "create_account" and record.get("account") == address:
                    await self._opened(address)
                found = observed(record, self.config, source)
                if found is not None and found.to_address == address:
                    stored += int((await writer.write(found)).changed)
            cursor = str(records[-1]["paging_token"])
            async with self.factory() as db:
                await cursors.write(db, self.name, address, cursor)
                await db.commit()
            if len(records) < PAGE:
                break
        return stored

    async def _opened(self, address: str) -> None:
        """A user platform wallet's account was created: poll it and start activation."""
        from app.payments.platform_wallets import refresh_activation  # noqa: PLC0415

        async with self.factory() as db:
            wallet = await db.scalar(
                select(UserPlatformWallet)
                .join(CustodyWallet, CustodyWallet.id == UserPlatformWallet.custody_wallet_id)
                .where(CustodyWallet.chain == Chain.STELLAR, CustodyWallet.address == address)
            )
            if wallet is None:
                return
            await db.refresh(wallet, ["custody_wallet"])
            await refresh_wallet(db, wallet.custody_wallet_id)
            await refresh_activation(db, wallet)
            await db.commit()
        logger.info("Stellar wallet %s was opened; activation started", address)


__all__ = ["StellarIndexer", "deposit_ref", "observed", "operation_index"]
