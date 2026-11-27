"""Circle (Arc and Solana in TESTNET and MAINNET, Phase 11): webhooks plus a sweep.

Circle's webhook is the stream: `transactions.inbound` notifications become
deposits, and `transactions.outbound` ones advance our transfers. The sweep reads
Circle's list-transactions for every watched wallet from a cursor (per wallet set
and chain) and catches whatever a webhook missed, within one sweep interval.

- A deposit is SEEN at Circle's CONFIRMED and FINAL at COMPLETE (Circle has waited
  for the chain's confirmations by then). Other states are ignored.
- Only USDC counts: the transaction's `tokenId` is resolved through Circle's token
  lookup and must be the chain's USDC contract or mint.
- `event_index` is derived from Circle's transaction id, so a webhook and the sweep
  store the same row.
- Notifications can arrive twice and out of order (CONFIRMED after COMPLETE): the
  sink is idempotent and never downgrades FINAL.
"""

from __future__ import annotations

import asyncio
import logging
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.indexers import cursors, sink
from app.indexers.base import Beat, ChainIndexer, DepositWriter
from app.indexers.sink import ObservedDeposit
from app.indexers.watchlist import watched_addresses
from app.models.deposits import DepositConfirmation, DepositSource
from app.models.payments import CircleCustodyWallet, CustodyWallet
from app.models.transfers import Transfer
from app.payments.core.config import ChainConfig
from app.payments.core.enums import Chain, ProviderKind
from app.payments.core.money import MoneyError, parse_amount
from app.payments.providers.circle.client import CircleClient
from app.payments.registry import chain_config, enabled_chains
from app.payments.transfer_engine import refresh_from_provider

logger = logging.getLogger(__name__)

CONFIRMATION = {"CONFIRMED": DepositConfirmation.SEEN, "COMPLETE": DepositConfirmation.FINAL}
# Re-read this much before the cursor: Circle lists by creation time, and a deposit
# created earlier can reach COMPLETE after later ones were seen
OVERLAP = timedelta(minutes=30)
WALLETS_PER_QUERY = 20


def event_index(circle_transaction_id: str) -> int:
    """A stable per-transaction index (Circle's id, hashed into 31 bits)."""
    return zlib.crc32(circle_transaction_id.encode()) & 0x7FFFFFFF


def chain_of(blockchain: str) -> Chain | None:
    """Which enabled Circle chain a Circle `blockchain` value is (ARC-TESTNET, …)."""
    for chain in enabled_chains():
        config = chain_config(chain)
        if config.provider == ProviderKind.CIRCLE and config.network_id == blockchain:
            return chain
    return None


async def observed(
    tx: dict[str, Any], config: ChainConfig, client: CircleClient, source: DepositSource
) -> ObservedDeposit | None:
    """A Circle inbound transaction (camelCase, as webhooks and the API give it) → a
    deposit; None unless it is USDC in a state we record."""
    confirmation = CONFIRMATION.get(str(tx.get("state") or ""))
    if confirmation is None or not tx.get("txHash") or not tx.get("tokenId"):
        return None
    token = await client.token(str(tx["tokenId"]))
    usdc = config.usdc
    address = str(token.get("tokenAddress") or "")
    if not usdc.address or address.lower() != usdc.address.lower():
        return None
    try:
        amount = parse_amount(str((tx.get("amounts") or ["0"])[0]), usdc).amount_base
    except MoneyError:
        return None
    created = str(tx.get("firstConfirmDate") or tx.get("createDate"))
    return ObservedDeposit(
        chain=config.chain,
        token=usdc.symbol.value,
        tx_hash=str(tx["txHash"]),
        event_index=event_index(str(tx["id"])),
        to_address=str(tx.get("destinationAddress") or ""),
        to_ref=None,
        from_address=str(tx.get("sourceAddress") or ""),
        amount_base=amount,
        block_time=datetime.fromisoformat(created.replace("Z", "+00:00")),
        source=source,
        confirmation=confirmation,
        detail={
            "circle": {
                "circle_transaction_id": str(tx["id"]),
                "circle_wallet_id": tx.get("walletId"),
                "state": str(tx["state"]),
                "raw": tx,
            }
        },
    )


async def handle_notification(
    db: AsyncSession, payload: dict[str, Any], client: CircleClient | None = None
) -> str:
    """A verified Circle notification, in the caller's transaction; what it did."""
    kind = str(payload.get("notificationType") or "")
    tx = payload.get("notification") or {}
    chain = chain_of(str(tx.get("blockchain") or ""))
    if kind not in ("transactions.inbound", "transactions.outbound") or chain is None:
        return "ignored"
    if kind == "transactions.outbound":
        transfer = await db.scalar(
            select(Transfer).where(Transfer.chain == chain, Transfer.provider_ref == str(tx["id"]))
        )
        if transfer is None:
            return "unknown transfer"
        await refresh_from_provider(db, transfer)
        return "transfer refreshed"
    found = await observed(tx, chain_config(chain), client or CircleClient(), DepositSource.WEBHOOK)
    if found is None:
        return "not a USDC deposit we record"
    watched = await watched_addresses(db, chain)
    if found.to_address not in watched:
        return "not a watched wallet"
    result = await sink.put(db, found)
    return "stored" if result.changed else "known"


class CircleIndexer(ChainIndexer):
    """The sweep for one Circle chain (the webhook route is its stream)."""

    def __init__(
        self,
        chain: Chain,
        factory: async_sessionmaker[AsyncSession],
        client: CircleClient | None = None,
    ) -> None:
        super().__init__(factory)
        self.chain = chain
        self.name = f"circle-{chain.value.lower()}"
        self.config = chain_config(chain)
        self.client = client or CircleClient()
        self.sweep_interval = settings.INDEXER_CIRCLE_SWEEP_SECONDS
        # The webhook may be quiet for long stretches: only the sweep beats
        self.stale_after_seconds = max(settings.INDEXER_STALE_SECONDS, int(self.sweep_interval * 3))
        self.stream_key = f"{settings.CIRCLE_WALLET_SET_ID}:{chain.value}"

    async def stream(self, writer: DepositWriter, beat: Beat) -> None:
        """Nothing to follow: Circle pushes webhooks. Beat so the runner stays healthy."""
        del writer
        while True:
            await beat()
            await asyncio.sleep(self.sweep_interval)

    async def _wallets(self) -> dict[str, str]:
        async with self.factory() as db:
            watched = await watched_addresses(db, self.chain)
            rows = (
                await db.execute(
                    select(CircleCustodyWallet.circle_wallet_id, CustodyWallet.address)
                    .join(CustodyWallet, CustodyWallet.id == CircleCustodyWallet.custody_wallet_id)
                    .where(CustodyWallet.chain == self.chain)
                )
            ).all()
        return {wallet_id: address for wallet_id, address in rows if address in watched}

    async def sweep(self, writer: DepositWriter) -> int:
        """Inbound transactions since the cursor (minus an overlap), every wallet."""
        wallets = await self._wallets()
        if not wallets:
            return 0
        async with self.factory() as db:
            cursor = await cursors.read(db, self.name, self.stream_key)
        since = datetime.fromisoformat(cursor) - OVERLAP if cursor else None
        newest = datetime.fromisoformat(cursor) if cursor else None
        stored = 0
        ids = sorted(wallets)
        for start in range(0, len(ids), WALLETS_PER_QUERY):
            page_after: str | None = None
            while True:
                txs = await self.client.list_inbound(
                    wallet_ids=ids[start : start + WALLETS_PER_QUERY],
                    since=since,
                    page_after=page_after,
                )
                for tx in txs:
                    found = await observed(tx, self.config, self.client, DepositSource.SWEEP)
                    if found is not None and found.to_address in wallets.values():
                        stored += int((await writer.write(found)).changed)
                    created = _when(tx.get("createDate"))
                    if created and (newest is None or created > newest):
                        newest = created
                if len(txs) < 50:
                    break
                page_after = str(txs[-1]["id"])
        if newest is not None:
            async with self.factory() as db:
                await cursors.write(db, self.name, self.stream_key, newest.isoformat())
                await db.commit()
        return stored


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


__all__ = ["CircleIndexer", "chain_of", "event_index", "handle_notification", "observed"]
