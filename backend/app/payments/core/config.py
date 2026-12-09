"""Per-chain, per-mode configuration (D-61)."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.payments.core.enums import Chain, EscrowKind, NetworkMode, ProviderKind, TokenSymbol
from app.payments.core.money import Money
from app.payments.core.tokens import TokenRef


@dataclass(frozen=True)
class FinalityRule:
    """When a transfer counts as final: confirmations (EVM) or a commitment level."""

    confirmations: int = 1
    commitment: str = ""


@dataclass(frozen=True)
class Endpoints:
    """Network endpoints, from env. Empty for the simulated provider."""

    rpc_url: str = ""
    horizon_url: str = ""
    circle_base_url: str = ""
    # Funds new Stellar accounts (LOCAL and TESTNET); empty where the GAS account must
    friendbot_url: str = ""


@dataclass(frozen=True)
class ChainConfig:
    """Everything the chain layer needs to know about one chain in one mode."""

    chain: Chain
    mode: NetworkMode
    provider: ProviderKind
    network_id: str  # "ARC-TESTNET", "SOL-DEVNET", a Stellar passphrase, "SIMULATED"
    display_name: str
    native_token: TokenRef
    payment_tokens: tuple[TokenRef, ...]
    escrow_kind: EscrowKind
    finality: FinalityRule
    explorer_tx_url: str  # template with {tx_hash}
    endpoints: Endpoints = field(default_factory=Endpoints)
    # EVM chains: the chain id wallets switch to (None when simulated or unknown)
    evm_chain_id: int | None = None

    def token(self, symbol: TokenSymbol | str) -> TokenRef:
        """The payment or native token with this symbol."""
        wanted = TokenSymbol(symbol)
        token = self.tokens_by_symbol.get(wanted.value)
        if token is not None:
            return token
        raise KeyError(f"{self.chain} has no {wanted} in {self.mode}")

    @property
    def tokens_by_symbol(self) -> dict[str, TokenRef]:
        """Native and payment tokens by symbol; a payment token wins a shared symbol.

        Arc's native gas token is also USDC (18 decimals) while its payments use the
        6-decimal ERC-20 interface, so balances and amounts mean the payment token.
        """
        return {t.symbol.value: t for t in (self.native_token, *self.payment_tokens)}

    def in_balance_units(self, money: Money, *, round_up: bool) -> Money:
        """`money` in the units balances, the ledger and gas use for its symbol.

        Only a native token that shares its symbol with a payment token differs: Arc's
        native USDC (18 decimals) and its USDC ERC-20 (6) are one balance, kept in the
        payment token's units. Round up for costs (gas is never under-counted), down for
        balances (never over-stated). Every other amount comes back unchanged.
        """
        token = money.token
        shared = self.tokens_by_symbol.get(token.symbol.value)
        if shared is None or shared == token:
            return money
        shift = token.decimals - shared.decimals
        if shift <= 0:
            return Money(money.amount_base * 10**-shift, shared)
        scale = 10**shift
        amount = -(-money.amount_base // scale) if round_up else money.amount_base // scale
        return Money(amount, shared)

    @property
    def usdc(self) -> TokenRef:
        """The chain's USDC (D-05)."""
        return self.token(TokenSymbol.USDC)

    def explorer_url(self, tx_hash: str) -> str:
        """A link to the transaction, or '' without a hash."""
        return self.explorer_tx_url.format(tx_hash=tx_hash) if tx_hash else ""
