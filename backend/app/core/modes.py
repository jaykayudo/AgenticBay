"""Network modes (D-59): one mode per deployment, each with its own database."""

from __future__ import annotations

import enum


class NetworkMode(enum.StrEnum):
    """Which networks a deployment talks to.

    LOCAL: developer machine; real Stellar on the quickstart container, Circle chains simulated.
    DEMO: every chain simulated. TESTNET: public test networks. MAINNET: real money.
    """

    LOCAL = "LOCAL"
    DEMO = "DEMO"
    TESTNET = "TESTNET"
    MAINNET = "MAINNET"
