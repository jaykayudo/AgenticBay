"""The two-superadmin limit holds in the database itself, not just in code (D-60)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

INSERT = text(
    "INSERT INTO admin_users (id, email, password_hash, role, superadmin_slot, is_active, "
    "failed_attempts) VALUES (gen_random_uuid(), :email, 'x', :role, :slot, true, 0)"
)


async def test_a_third_superadmin_cannot_be_inserted_directly(db: AsyncSession) -> None:
    await db.execute(INSERT, {"email": "a@x.io", "role": "SUPERADMIN", "slot": 1})
    await db.execute(INSERT, {"email": "b@x.io", "role": "SUPERADMIN", "slot": 2})
    for slot in (1, 2, 3):
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                await db.execute(
                    INSERT, {"email": f"c{slot}@x.io", "role": "SUPERADMIN", "slot": slot}
                )


@pytest.mark.parametrize(("role", "slot"), [("SUPERADMIN", None), ("OPS", 1), ("FINANCE", 2)])
async def test_slot_is_set_exactly_for_superadmins(
    db: AsyncSession, role: str, slot: int | None
) -> None:
    with pytest.raises(IntegrityError, match="ck_admin_users_superadmin_has_slot"):
        await db.execute(INSERT, {"email": "x@x.io", "role": role, "slot": slot})
