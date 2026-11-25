"""Rotating KEY_MASTER_KEY: re-encrypt every secret under a new master key (D-58).

Covers everything encrypted under the master key: managed keys, admin TOTP
secrets and agents' orchestrator keys. Run it, then set KEY_MASTER_KEY to the new
key and restart every process. One transaction: all rows move, or none.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt, encrypt
from app.models.admin import AdminUser
from app.models.agents import ORCHESTRATOR_KEY_CONTEXT, Agent
from app.models.payments import ManagedKey
from app.payments.keys.local import key_context


@dataclass
class RotationReport:
    """How many secrets were re-encrypted."""

    managed_keys: int = 0
    admin_totp: int = 0
    agent_keys: int = 0


def _move(token: str, context: str, old: str, new: str) -> str:
    return encrypt(decrypt(token, context=context, master_key=old), context=context, master_key=new)


async def rotate_master_key(db: AsyncSession, *, old_key: str, new_key: str) -> RotationReport:
    """Re-encrypt every secret from `old_key` to `new_key`; the caller commits."""
    report = RotationReport()
    now = datetime.now(UTC)
    for row in await db.scalars(select(ManagedKey).with_for_update()):
        row.encrypted_secret = _move(row.encrypted_secret, key_context(row.id), old_key, new_key)
        row.key_version += 1
        row.rotated_at = now
        report.managed_keys += 1
    for admin in await db.scalars(
        select(AdminUser).where(AdminUser.totp_secret_encrypted.is_not(None)).with_for_update()
    ):
        assert admin.totp_secret_encrypted is not None
        admin.totp_secret_encrypted = _move(
            admin.totp_secret_encrypted, f"admin_totp:{admin.id}", old_key, new_key
        )
        report.admin_totp += 1
    for agent in await db.scalars(select(Agent).with_for_update()):
        agent.orchestrator_key_encrypted = _move(
            agent.orchestrator_key_encrypted, ORCHESTRATOR_KEY_CONTEXT, old_key, new_key
        )
        report.agent_keys += 1
    await db.flush()
    return report
