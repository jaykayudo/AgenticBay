"""Outgoing transfers from custody wallets."""

from __future__ import annotations

import abc

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.core.money import Money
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
    ) -> TransferRef:
        """Submit a transfer; a repeated key returns the first transfer."""

    @abc.abstractmethod
    async def get(self, db: AsyncSession, ref: TransferRef) -> TransferStatus:
        """The transfer's current state."""
