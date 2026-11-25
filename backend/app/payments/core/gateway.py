"""PaymentGateway: one chain's wallets, escrow, transfers, addresses and requests."""

from __future__ import annotations

from dataclasses import dataclass

from app.payments.core.addresses import AddressService
from app.payments.core.config import ChainConfig
from app.payments.core.escrow import EscrowStrategy
from app.payments.core.money import Money
from app.payments.core.requests import build_payment_request
from app.payments.core.transfers import TransferService
from app.payments.core.types import DepositTarget, PaymentRequest
from app.payments.core.wallets import WalletProvider


@dataclass(frozen=True)
class PaymentGateway:
    """The facade money features use for one chain, whatever the provider."""

    config: ChainConfig
    wallets: WalletProvider
    transfers: TransferService
    addresses: AddressService
    escrow: EscrowStrategy

    def explorer_url(self, tx_hash: str) -> str:
        """A link to a transaction."""
        return self.config.explorer_url(tx_hash)

    def payment_request(self, target: DepositTarget, money: Money) -> PaymentRequest:
        """What a payer's wallet needs to pay `money` to `target`."""
        return build_payment_request(self.config, target, money)
