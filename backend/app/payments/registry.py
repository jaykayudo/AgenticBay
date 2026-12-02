"""Gateways for this deployment's mode, built lazily, with the mode safety rules (D-59).

- The simulated provider is refused outside LOCAL and DEMO.
- In TESTNET and MAINNET, each enabled chain's endpoints and keys must match the
  mode: a devnet RPC or testnet Horizon in MAINNET, or a Circle TEST_API_KEY in
  MAINNET (LIVE_API_KEY in TESTNET), stops startup.
- Stellar runs on our keys and Horizon (STELLAR_LOCAL) in TESTNET and MAINNET, and in
  LOCAL with STELLAR_LOCAL_HORIZON (the quickstart container).

This module is the only place that imports providers (import-linter contract).
"""

from __future__ import annotations

import logging
from functools import cache

from app.core.config import settings
from app.payments.chains import all_configs
from app.payments.core.config import ChainConfig
from app.payments.core.enums import Chain, NetworkMode, ProviderKind
from app.payments.core.gateway import PaymentGateway
from app.payments.keys.registry import get_key_manager

logger = logging.getLogger(__name__)

SIMULATION_MODES = frozenset({NetworkMode.LOCAL, NetworkMode.DEMO})
_BUILT_PROVIDERS = frozenset(
    {ProviderKind.SIMULATED, ProviderKind.CIRCLE, ProviderKind.STELLAR_LOCAL}
)
CIRCLE_KEY_PREFIX = {NetworkMode.TESTNET: "TEST_API_KEY:", NetworkMode.MAINNET: "LIVE_API_KEY:"}


class ChainConfigError(RuntimeError):
    """The chain configuration is unsafe or wrong for the mode."""


class ChainUnavailableError(LookupError):
    """The chain isn't enabled (or its provider isn't available) in this deployment."""


def chain_config(chain: Chain, mode: NetworkMode | None = None) -> ChainConfig:
    """The chain's config in `mode` (default: this deployment's mode)."""
    return all_configs()[chain][mode or settings.NETWORK_MODE]


def configured_chains() -> list[Chain]:
    """ENABLED_CHAINS, parsed (unknown names are a configuration error)."""
    names = [n.strip().upper() for n in settings.ENABLED_CHAINS.split(",") if n.strip()]
    try:
        return [Chain(name) for name in names]
    except ValueError as exc:
        raise ChainConfigError(f"ENABLED_CHAINS has an unknown chain: {exc}") from exc


def enabled_chains(mode: NetworkMode | None = None) -> list[Chain]:
    """Chains users can pay on now: configured, and with a provider available."""
    out = []
    for chain in configured_chains():
        provider = chain_config(chain, mode).provider
        if provider in _BUILT_PROVIDERS:
            out.append(chain)
        else:
            logger.warning("%s is enabled but its %s provider arrives in Phase 11", chain, provider)
    return out


def _endpoint_problems(config: ChainConfig) -> list[str]:
    mode, endpoints, problems = config.mode, config.endpoints, []
    testnet = mode == NetworkMode.TESTNET
    if config.provider == ProviderKind.CIRCLE:
        # One host for both networks: the API key's prefix says which one it is
        key, wanted = settings.CIRCLE_API_KEY, CIRCLE_KEY_PREFIX[mode]
        if not key:
            problems.append(f"{config.chain}: CIRCLE_API_KEY is required in {mode}")
        elif not key.startswith(wanted):
            problems.append(f"{config.chain}: CIRCLE_API_KEY must be a {wanted}… key in {mode}")
        if not settings.CIRCLE_WALLET_SET_ID:
            problems.append(f"{config.chain}: CIRCLE_WALLET_SET_ID is required in {mode}")
        if not endpoints.circle_base_url.startswith("https://"):
            problems.append(f"{config.chain}: CIRCLE_BASE_URL must be an https URL")
    if config.chain == Chain.SOLANA:
        rpc = endpoints.rpc_url.lower()
        if not rpc:
            problems.append("SOLANA: SOLANA_RPC_URL is required in TESTNET and MAINNET")
        elif testnet and "devnet" not in rpc and "testnet" not in rpc:
            problems.append("SOLANA: SOLANA_RPC_URL must be a devnet RPC in TESTNET")
        elif not testnet and ("devnet" in rpc or "testnet" in rpc):
            problems.append("SOLANA: SOLANA_RPC_URL is a devnet RPC in MAINNET")
    if config.chain == Chain.STELLAR and config.provider in _BUILT_PROVIDERS:
        horizon = endpoints.horizon_url.lower()
        if not horizon:
            problems.append(f"STELLAR: STELLAR_HORIZON_URL is required in {mode}")
        if testnet and "testnet" not in horizon:
            problems.append("STELLAR: STELLAR_HORIZON_URL must be testnet Horizon in TESTNET")
        if not testnet and "testnet" in horizon:
            problems.append("STELLAR: STELLAR_HORIZON_URL is testnet Horizon in MAINNET")
    return problems


def check_chain_configs(mode: NetworkMode | None = None) -> None:
    """Startup check: raise ChainConfigError if any enabled chain is unsafe for the mode."""
    current = mode or settings.NETWORK_MODE
    problems: list[str] = []
    for chain in configured_chains():
        config = chain_config(chain, current)
        if config.provider == ProviderKind.SIMULATED and current not in SIMULATION_MODES:
            problems.append(f"{chain}: the simulated provider is only allowed in LOCAL and DEMO")
        if current not in SIMULATION_MODES and config.provider in _BUILT_PROVIDERS:
            problems.extend(_endpoint_problems(config))
    if problems:
        raise ChainConfigError("Chain configuration refused:\n  - " + "\n  - ".join(problems))


@cache
def get_gateway(chain: Chain) -> PaymentGateway:
    """The chain's gateway in this deployment's mode."""
    if chain not in enabled_chains():
        raise ChainUnavailableError(f"{chain} is not enabled in {settings.NETWORK_MODE}")
    config = chain_config(chain)
    if config.provider == ProviderKind.SIMULATED:
        if settings.NETWORK_MODE not in SIMULATION_MODES:
            raise ChainConfigError("the simulated provider is only allowed in LOCAL and DEMO")
        # Imported here so a mode only loads the provider it uses (the Circle SDK is heavy).
        from app.payments.providers.simulated.gateway import (  # noqa: PLC0415
            build_gateway as build_simulated,
        )

        return build_simulated(config, get_key_manager())
    if config.provider == ProviderKind.CIRCLE:
        from app.payments.providers.circle.provider import (  # noqa: PLC0415
            build_gateway as build_circle,
        )

        return build_circle(config)
    if config.provider == ProviderKind.STELLAR_LOCAL:
        from app.payments.providers.stellar.provider import (  # noqa: PLC0415
            build_gateway as build_stellar,
        )

        return build_stellar(config, get_key_manager())
    raise ChainUnavailableError(f"{chain}'s {config.provider} provider arrives in Phase 11")


def simulation_enabled() -> bool:
    """Whether the dev simulate routes and the simulated chain run in this deployment."""
    return settings.NETWORK_MODE in SIMULATION_MODES
