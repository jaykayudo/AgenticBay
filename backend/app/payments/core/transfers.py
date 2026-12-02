"""Outgoing transfers from custody wallets."""

from __future__ import annotations

import abc

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.core.money import Money
from app.payments.core.tokens import TokenRef
from app.payments.core.types import CustodyWalletRef, TransferRef, TransferStatus


class TransferService(abc.ABC):
    """Sends tokens; idempotent per `idempotency_key`."""

    @abc.abstractmethod
    async def send(
        self,
        db: AsyncSession,
        from_wallet: CustodyWalletRef,
        to_address: str,
        to_ref: str,
        money: Money,
        idempotency_key: str,
        fee_payer: CustodyWalletRef | None = None,
    ) -> TransferRef:
        """Submit a transfer; a repeated key returns the first transfer.

        `fee_payer` fronts the gas instead of the sender (the platform GAS wallet:
        a Solana fee payer, a Stellar fee bump, an Arc paymaster).
        """

    @abc.abstractmethod
    async def get(self, db: AsyncSession, ref: TransferRef) -> TransferStatus:
        """The transfer's current state."""

    async def open_trustline(
        self, db: AsyncSession, wallet: CustodyWalletRef, token: TokenRef, idempotency_key: str
    ) -> TransferRef:
        """Stellar: submit `changeTrust(token)` from `wallet` (paid from its XLM)."""
        raise NotImplementedError(f"{wallet.chain} has no trustlines")
