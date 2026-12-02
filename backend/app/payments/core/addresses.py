"""Address checks: format, whether it can receive a token, signatures."""

from __future__ import annotations

import abc

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.core.encoding import (
    AddressFormatError,
    normalize_evm,
    normalize_solana,
    normalize_stellar,
)
from app.payments.core.enums import Chain
from app.payments.core.signatures import verify_wallet_signature
from app.payments.core.tokens import TokenRef
from app.payments.core.types import Readiness

_NORMALIZERS = {
    Chain.ARC: normalize_evm,
    Chain.SOLANA: normalize_solana,
    Chain.STELLAR: normalize_stellar,
}


def normalize_address(chain: Chain, address: str) -> str:
    """The canonical form of `address` on `chain`, or AddressFormatError."""
    return _NORMALIZERS[chain](address.strip())


class AddressService(abc.ABC):
    """Address rules for one chain."""

    def __init__(self, chain: Chain) -> None:
        self.chain = chain

    def validate(self, address: str) -> str:
        """The canonical address, or AddressFormatError."""
        return normalize_address(self.chain, address)

    @abc.abstractmethod
    async def check_can_receive(self, db: AsyncSession, address: str, token: TokenRef) -> Readiness:
        """Whether `address` can receive `token` now, and what to fix if not."""

    def verify_signature(self, address: str, message: str, signature: str) -> bool:
        """Whether the address's key signed `message` (wallet connect, D-39)."""
        return verify_wallet_signature(self.chain, address, message, signature)


__all__ = ["AddressFormatError", "AddressService", "normalize_address"]
