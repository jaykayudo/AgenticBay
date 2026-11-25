"""`uv run python -m app.indexers`: the indexer process (the `indexers` compose service)."""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.database import AsyncSessionLocal
from app.core.startup import run_startup_checks
from app.indexers.registry import build_indexers
from app.indexers.runner import IndexerRunner

logger = logging.getLogger("app.indexers")


async def main() -> None:
    """Startup guard, then every indexer until SIGTERM or SIGINT."""
    await run_startup_checks()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    runner = IndexerRunner(build_indexers(AsyncSessionLocal), AsyncSessionLocal)
    await runner.run(stop)
    logger.info("Indexers stopped")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    asyncio.run(main())
