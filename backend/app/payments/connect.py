"""Wallet connect: proving an external address is the user's (D-39).

`challenge` stores a one-time nonce message in Redis (five minutes); the user
signs it with the wallet; `verify` checks the signature with the chain's rules
(EIP-191 on Arc, ed25519 on Solana and Stellar) and records the address in
`user_connected_addresses`. A deposit from a connected address of the invoice's
user sets the invoice's refund address (the matcher).
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.models.user_wallets import UserConnectedAddress
from app.payments.core.addresses import AddressFormatError
from app.payments.core.enums import Chain
from app.payments.platform_wallets import WalletError
from app.payments.registry import get_gateway

CHALLENGE_TTL_SECONDS = 300
_PREFIX = "wallet_connect"


def _key(user_id: uuid.UUID, chain: Chain, address: str) -> str:
    return f"{_PREFIX}:{user_id}:{chain.value}:{address}"


def _address(chain: Chain, address: str) -> str:
    try:
        return get_gateway(chain).addresses.validate(address)
    except AddressFormatError as exc:
        raise WalletError("INVALID_ADDRESS", str(exc), 422) from exc


async def challenge(user_id: uuid.UUID, chain: Chain, address: str) -> dict[str, str]:
    """A message for the wallet to sign (valid five minutes, once)."""
    canonical = _address(chain, address)
    nonce = secrets.token_hex(16)
    message = (
        "Agentic Bay: connect this wallet to your account.\n\n"
        f"Chain: {chain.value}\nAddress: {canonical}\nNonce: {nonce}\n"
        f"Issued: {datetime.now(UTC).isoformat(timespec='seconds')}"
    )
    await (await get_redis()).set(
        _key(user_id, chain, canonical), message, ex=CHALLENGE_TTL_SECONDS
    )
    return {"chain": chain.value, "address": canonical, "message": message}


async def verify(
    db: AsyncSession, user_id: uuid.UUID, chain: Chain, address: str, signature: str
) -> UserConnectedAddress:
    """Check the signed challenge and record the address (the challenge is used up)."""
    canonical = _address(chain, address)
    stored = await (await get_redis()).getdel(_key(user_id, chain, canonical))
    if stored is None:
        raise WalletError("NO_CHALLENGE", "Ask for a new challenge: it expired or was used.", 422)
    message = stored.decode() if isinstance(stored, bytes) else str(stored)
    if not get_gateway(chain).addresses.verify_signature(canonical, message, signature):
        raise WalletError("BAD_SIGNATURE", "The signature doesn't match this address.", 422)
    row = await db.scalar(
        select(UserConnectedAddress).where(
            UserConnectedAddress.user_id == user_id,
            UserConnectedAddress.chain == chain,
            UserConnectedAddress.address == canonical,
        )
    )
    now = datetime.now(UTC)
    if row is None:
        row = UserConnectedAddress(
            id=uuid.uuid4(), user_id=user_id, chain=chain, address=canonical, verified_at=now
        )
        db.add(row)
    else:
        row.verified_at = now
    await db.flush()
    return row


async def is_connected(db: AsyncSession, user_id: uuid.UUID, chain: Chain, address: str) -> bool:
    """Whether the user proved they own `address` on `chain`."""
    found = await db.scalar(
        select(UserConnectedAddress.id).where(
            UserConnectedAddress.user_id == user_id,
            UserConnectedAddress.chain == chain,
            UserConnectedAddress.address == address,
        )
    )
    return found is not None


__all__ = ["CHALLENGE_TTL_SECONDS", "challenge", "is_connected", "verify"]
