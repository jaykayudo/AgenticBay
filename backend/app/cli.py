"""Operator commands: `uv run python -m app.cli <command>`.

Commands:
  reindex-status   Copy every agent's status into the search index (agent_embeddings).
                   Run once after deploying the index status sync (GAP-AGT-01).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import Any

from app.core.database import AsyncSessionLocal
from app.services.agent_index_service import RESYNC_ALL_STATUSES


async def reindex_status() -> int:
    """Resync agent_embeddings.status from agents.status; prints how many rows changed."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(RESYNC_ALL_STATUSES)
        await db.commit()
    changed = int(getattr(result, "rowcount", 0) or 0)
    print(f"reindex-status: {changed} index row(s) updated")
    return 0


COMMANDS: dict[str, Callable[[], Coroutine[Any, Any, int]]] = {
    "reindex-status": reindex_status,
}


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run the chosen command; returns the exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=sorted(COMMANDS))
    args = parser.parse_args(argv)
    return asyncio.run(COMMANDS[args.command]())


if __name__ == "__main__":
    sys.exit(main())
