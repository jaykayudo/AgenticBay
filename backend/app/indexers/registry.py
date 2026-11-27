"""The indexers this deployment runs: one per enabled chain, by its provider.

- SIMULATED (LOCAL, DEMO): the simulated indexer.
- STELLAR_LOCAL: Horizon payments per watched account (`app.indexers.stellar`).
- CIRCLE (Arc, Solana): Circle's webhook is the stream; a list-transactions sweep
  catches what it missed (`app.indexers.circle`).
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AsyncSessionLocal
from app.indexers.base import ChainIndexer
from app.payments.core.enums import Chain, ProviderKind
from app.payments.registry import chain_config, enabled_chains

logger = logging.getLogger(__name__)


def build_indexers(
    factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> list[ChainIndexer]:
    """One indexer per enabled chain whose provider has one."""
    indexers: list[ChainIndexer] = []
    for chain in enabled_chains():
        provider = chain_config(chain).provider
        if provider == ProviderKind.SIMULATED:
            from app.indexers.simulated import SimulatedIndexer  # noqa: PLC0415

            indexers.append(SimulatedIndexer(chain, factory))
        elif provider == ProviderKind.STELLAR_LOCAL:
            from app.indexers.stellar import StellarIndexer  # noqa: PLC0415

            indexers.append(StellarIndexer(factory))
        elif provider == ProviderKind.CIRCLE:
            from app.indexers.circle import CircleIndexer  # noqa: PLC0415

            indexers.append(CircleIndexer(chain, factory))
        else:
            logger.warning("No indexer for %s (%s)", chain, provider)
    return indexers


def indexer_for(
    chain: Chain, factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal
) -> ChainIndexer | None:
    """The chain's indexer, or None."""
    return next((i for i in build_indexers(factory) if i.chain == chain), None)
