"""What an indexer is (D-51): a chain, a stream and a sweep.

- `stream(writer, beat)` follows the chain live (websocket, Horizon stream, or a
  poll loop) and runs until cancelled.
- `sweep(writer)` is one catch-up pass over watched addresses: whatever the
  stream missed (a restart, a dropped connection), and SEEN deposits that are
  final now. The runner calls it every `sweep_interval` seconds; the payment-hint
  endpoint calls it once.

Both hand deposits to the `DepositWriter`, which stores each one exactly once.
"""

from __future__ import annotations

import abc
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexers import sink
from app.indexers.sink import ObservedDeposit, SinkResult
from app.payments.core.enums import Chain

Beat = Callable[[], Awaitable[None]]


class DepositWriter:
    """Stores observed deposits, each in its own transaction (with its outbox event)."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory

    async def write(self, observed: ObservedDeposit) -> SinkResult:
        """Store one deposit and commit."""
        async with self.factory() as db:
            result = await sink.put(db, observed)
            await db.commit()
        return result


class ChainIndexer(abc.ABC):
    """One chain's indexer."""

    name: str
    chain: Chain
    sweep_interval: float = 30.0
    # A heartbeat older than this is an outage (indexers.heartbeat_check alerts)
    stale_after_seconds: int = 120

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory

    @abc.abstractmethod
    async def stream(self, writer: DepositWriter, beat: Beat) -> None:
        """Follow the chain until cancelled; call `beat()` while healthy."""

    @abc.abstractmethod
    async def sweep(self, writer: DepositWriter) -> int:
        """One catch-up pass; returns how many deposits it stored or finalized."""
