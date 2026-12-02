"""Wallets we hold keys for, on one chain."""

from __future__ import annotations

import abc

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.core.money import Money
from app.payments.core.types import CustodyWalletRef


class WalletProvider(abc.ABC):
    """Creates custody wallets and reads balances."""

    @abc.abstractmethod
    async def create_wallet(
        self, db: AsyncSession, *, label: str, open_accounts: bool = True
    ) -> CustodyWalletRef:
        """A new custody wallet (its `custody_wallets` row and provider row).

        `open_accounts=False` leaves activation to the owner (user platform wallets):
        on the simulated chain no token account, trustline or native balance exists yet.
        """

    @abc.abstractmethod
    async def get_balances(self, db: AsyncSession, address: str) -> list[Money]:
        """Confirmed balances of every known token at `address`."""
