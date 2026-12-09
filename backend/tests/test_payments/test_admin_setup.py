"""The console's setup status and creating platform and escrow wallets from it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import AUD_ACCESS, AUD_STEP_UP, _encode, decode_token
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole, AdminUser
from app.payments.network_fees import set_network_fee
from app.payments.registry import enabled_chains
from tests.admin_helpers import admin_client, signed_in_admin


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def step_up(admin_row: AdminUser, headers: dict[str, str]) -> dict[str, str]:
    """A step-up token for this admin's session (TOTP itself is tested in test_admin_auth)."""
    access = headers["Authorization"].removeprefix("Bearer ")
    claims = decode_token(access, AUD_ACCESS)
    token = _encode({"sub": str(admin_row.id), "sid": str(claims.session_id)}, AUD_STEP_UP, 300)
    return {**headers, "X-Admin-Step-Up": token}


def chain_status(body: dict, chain: str) -> dict:
    return next(c for c in body["chains"] if c["chain"] == chain)


async def test_setup_status_lists_what_each_chain_is_missing(db: AsyncSession) -> None:
    _, ops = await signed_in_admin(db, "ops@ops.io", AdminRole.OPS)
    # The fixture opens every chain with a zero fee; take Arc's away
    await set_network_fee(
        db,
        chain=enabled_chains()[0],
        token="USDC",
        amount_base=0,
        is_active=False,
        by=None,
        reason="t",
    )
    await db.commit()

    async with admin_client(db) as http:
        body = (await http.get("/api/admin/setup-status", headers=ops)).json()

    first = chain_status(body, enabled_chains()[0].value)
    assert body["ready"] is False
    assert first["issues"] == ["NETWORK_FEE_NOT_SET", "PLATFORM_WALLETS_MISSING", "ESCROW_MISSING"]
    assert first["missingPlatformWallets"] == ["FEES", "GAS"]


async def test_a_superadmin_creates_wallets_with_a_step_up(db: AsyncSession) -> None:
    _, fin = await signed_in_admin(db, "fin@ops.io", AdminRole.FINANCE)
    root, root_headers = await signed_in_admin(db, "root@ops.io", AdminRole.SUPERADMIN)
    await db.commit()

    async with admin_client(db) as http:
        finance = await http.post("/api/admin/wallets/platform/ARC", headers=fin)
        no_step_up = await http.post("/api/admin/wallets/platform/ARC", headers=root_headers)
        created = await http.post(
            "/api/admin/wallets/platform/ARC", headers=step_up(root, root_headers)
        )
        again = await http.post(
            "/api/admin/wallets/platform/ARC", headers=step_up(root, root_headers)
        )
        escrow = await http.post(
            "/api/admin/wallets/escrow/ARC", json={"count": 2}, headers=step_up(root, root_headers)
        )
        status = (await http.get("/api/admin/setup-status", headers=root_headers)).json()

    assert finance.status_code == 403
    assert no_step_up.status_code == 403
    assert no_step_up.json()["detail"]["code"] == "STEP_UP_REQUIRED"
    assert created.status_code == 201, created.text
    assert sorted(w["purpose"] for w in created.json()["platform"]) == ["FEES", "GAS"]
    assert created.json()["simulatedGasFunded"] is True
    # Idempotent: the same wallets, and the GAS wallet is already topped up
    assert [w["id"] for w in again.json()["platform"]] == [
        w["id"] for w in created.json()["platform"]
    ]
    assert again.json()["simulatedGasFunded"] is False
    assert escrow.status_code == 201 and len(escrow.json()["escrow"]) == 2
    assert chain_status(status, "ARC")["issues"] == []

    actions = list(
        await db.scalars(select(AdminAuditLog.action).order_by(AdminAuditLog.created_at))
    )
    assert actions.count("wallets.bootstrap_platform") == 2
    assert "wallets.bootstrap_escrow" in actions
