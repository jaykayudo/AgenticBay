"""Token references (D-05: USDC is the only payment token)."""

from __future__ import annotations

from dataclasses import dataclass

from app.payments.core.enums import Chain, TokenSymbol


@dataclass(frozen=True)
class TokenRef:
    """A token on one chain: its symbol, decimals and on-chain identity.

    `address` is the ERC-20 contract (Arc), the SPL mint (Solana) or the asset
    issuer (Stellar); None for a chain's native token.
    """

    chain: Chain
    symbol: TokenSymbol
    decimals: int
    address: str | None = None
    native: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.decimals <= 36:
            raise ValueError(f"{self.symbol} decimals out of range: {self.decimals}")

    @property
    def key(self) -> str:
        """A stable id, e.g. `SOLANA:USDC`."""
        return f"{self.chain.value}:{self.symbol.value}"

    def __str__(self) -> str:
        return self.key
