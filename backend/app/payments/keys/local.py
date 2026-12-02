"""LocalKeyManager: secrets encrypted with AES-256-GCM under KEY_MASTER_KEY (D-58).

A secret is decrypted only inside `sign()`. Each row's ciphertext is bound to the
key's id, so a secret copied to another row doesn't decrypt.
"""

from __future__ import annotations

import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt, encrypt
from app.models.payments import KeyAlgorithm, ManagedKey
from app.payments.keys.base import KeyManager, KeyManagerError, KeyRef


def key_context(key_id: uuid.UUID) -> str:
    """The associated data binding a secret to its row."""
    return f"managed_key:{key_id}"


def _generate(algorithm: KeyAlgorithm) -> tuple[bytes, bytes]:
    """(raw private key, raw public key)."""
    if algorithm == KeyAlgorithm.ED25519:
        ed = Ed25519PrivateKey.generate()
        secret = ed.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        public = ed.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return secret, public
    ecdsa = ec.generate_private_key(ec.SECP256K1())
    secret = ecdsa.private_numbers().private_value.to_bytes(32, "big")
    public = ecdsa.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return secret, public


def _sign(algorithm: KeyAlgorithm, secret: bytes, payload: bytes) -> bytes:
    if algorithm == KeyAlgorithm.ED25519:
        return Ed25519PrivateKey.from_private_bytes(secret).sign(payload)
    private = ec.derive_private_key(int.from_bytes(secret, "big"), ec.SECP256K1())
    return private.sign(payload, ec.ECDSA(hashes.SHA256()))


def verify(algorithm: KeyAlgorithm, public_key: bytes, payload: bytes, signature: bytes) -> bool:
    """Whether `signature` signs `payload` under `public_key`."""
    try:
        if algorithm == KeyAlgorithm.ED25519:
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
        else:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), public_key).verify(
                signature, payload, ec.ECDSA(hashes.SHA256())
            )
    except InvalidSignature:
        return False
    return True


class LocalKeyManager(KeyManager):
    """Keys in `managed_keys`, encrypted under KEY_MASTER_KEY."""

    async def create_key(self, db: AsyncSession, purpose: str, algorithm: KeyAlgorithm) -> KeyRef:
        """A new key pair; only the public key leaves this method."""
        secret, public = _generate(algorithm)
        key_id = uuid.uuid4()
        db.add(
            ManagedKey(
                id=key_id,
                purpose=purpose,
                algorithm=algorithm,
                public_key=public.hex(),
                encrypted_secret=encrypt(secret, context=key_context(key_id)),
                key_version=1,
            )
        )
        await db.flush()
        return KeyRef(key_id, algorithm, public)

    async def _row(self, db: AsyncSession, key_id: uuid.UUID) -> ManagedKey:
        row = await db.get(ManagedKey, key_id)
        if row is None:
            raise KeyManagerError(f"no managed key {key_id}")
        return row

    async def public_key(self, db: AsyncSession, key_id: uuid.UUID) -> KeyRef:
        """The key's public half."""
        row = await self._row(db, key_id)
        return KeyRef(row.id, row.algorithm, bytes.fromhex(row.public_key))

    async def sign(self, db: AsyncSession, key_id: uuid.UUID, payload: bytes) -> bytes:
        """Decrypt the secret, sign, and drop the secret."""
        row = await self._row(db, key_id)
        secret = decrypt(row.encrypted_secret, context=key_context(row.id))
        return _sign(row.algorithm, secret, payload)
