"""The key manager interface. LOCAL now; AWS KMS, GCP KMS or Vault replace it before mainnet."""

from __future__ import annotations

import abc
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import KeyAlgorithm


@dataclass(frozen=True)
class KeyRef:
    """A managed key: its id, algorithm and public key (raw bytes)."""

    id: uuid.UUID
    algorithm: KeyAlgorithm
    public_key: bytes


class KeyManagerError(RuntimeError):
    """The key is missing or can't be used."""


class KeyManager(abc.ABC):
    """Creates keys and signs with them; private keys never leave it."""

    @abc.abstractmethod
    async def create_key(self, db: AsyncSession, purpose: str, algorithm: KeyAlgorithm) -> KeyRef:
        """A new key pair; the secret is stored encrypted."""

    @abc.abstractmethod
    async def public_key(self, db: AsyncSession, key_id: uuid.UUID) -> KeyRef:
        """The key's public half."""

    @abc.abstractmethod
    async def sign(self, db: AsyncSession, key_id: uuid.UUID, payload: bytes) -> bytes:
        """A signature of `payload` (Ed25519, or ECDSA-SHA256 DER for secp256k1)."""
