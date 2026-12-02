"""Runs every indexer in one asyncio loop, each loop supervised (D-51).

Per indexer there are two tasks: its stream and a sweep loop. A crash restarts
only that task, after an exponential backoff (reset once it has run healthily for
a while). Both loops beat the indexer's heartbeat. `stop` ends everything
(SIGTERM in `__main__`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexers import heartbeat
from app.indexers.base import ChainIndexer, DepositWriter

logger = logging.getLogger(__name__)

HEALTHY_AFTER_SECONDS = 60.0


@dataclass
class TaskStats:
    """How a supervised task has fared (for logs and tests)."""

    starts: int = 0
    crashes: int = 0
    errors: list[str] = field(default_factory=list)


class IndexerRunner:
    """Supervises every indexer's stream and sweep loop."""

    def __init__(
        self,
        indexers: list[ChainIndexer],
        factory: async_sessionmaker[AsyncSession],
        *,
        backoff_base: float = 1.0,
        backoff_max: float = 60.0,
    ) -> None:
        self.indexers = indexers
        self.writer = DepositWriter(factory)
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.stats: dict[str, TaskStats] = {}

    async def run(self, stop: asyncio.Event) -> None:
        """Run until `stop` is set."""
        tasks = []
        for indexer in self.indexers:
            tasks.append(
                asyncio.create_task(
                    self._supervise(f"{indexer.name}:stream", self._stream(indexer), stop)
                )
            )
            tasks.append(
                asyncio.create_task(
                    self._supervise(f"{indexer.name}:sweep", self._sweep_loop(indexer), stop)
                )
            )
        logger.info("Indexers running: %s", ", ".join(i.name for i in self.indexers) or "none")
        await stop.wait()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _stream(self, indexer: ChainIndexer) -> Callable[[], Awaitable[None]]:
        async def run() -> None:
            async def beat() -> None:
                await heartbeat.beat(indexer.name)

            await indexer.stream(self.writer, beat)

        return run

    def _sweep_loop(self, indexer: ChainIndexer) -> Callable[[], Awaitable[None]]:
        async def run() -> None:
            while True:
                await indexer.sweep(self.writer)
                await heartbeat.beat(indexer.name)
                await asyncio.sleep(indexer.sweep_interval)

        return run

    async def _supervise(
        self, label: str, body: Callable[[], Awaitable[None]], stop: asyncio.Event
    ) -> None:
        stats = self.stats.setdefault(label, TaskStats())
        failures = 0
        while not stop.is_set():
            stats.starts += 1
            started = asyncio.get_running_loop().time()
            try:
                await body()
                return  # a loop that ends by itself is done
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                stats.crashes += 1
                stats.errors.append(repr(exc))
                logger.exception("Indexer task %s crashed; restarting it", label)
            if asyncio.get_running_loop().time() - started >= HEALTHY_AFTER_SECONDS:
                failures = 0
            failures += 1
            delay = min(self.backoff_base * 2 ** (failures - 1), self.backoff_max)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
