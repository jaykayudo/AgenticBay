"""The D-60 role matrix over every admin endpoint (Phase 17 acceptance).

`MATRIX` lists each admin route with the roles allowed to call it. Every role calls
every route: an allowed role must get past authorization (any status but 401/403;
ids are random, so 404s are expected), the others must get 403. A route missing
from the table fails the test, so new endpoints have to be placed in the matrix.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import AdminAuthService
from app.admin.deps import get_admin_auth
from app.api.deps import get_session
from app.core import redis as redis_module
from app.main import app
from app.models.admin import AdminRole
from tests.admin_helpers import signed_in_admin
from tests.fakes import FakeRedis

SUPER, OPS, FIN = AdminRole.SUPERADMIN, AdminRole.OPS, AdminRole.FINANCE
ANY = frozenset(AdminRole)
OPS_ONLY = frozenset({OPS, SUPER})
MONEY = frozenset({FIN, SUPER})
SUPER_ONLY = frozenset({SUPER})
NOBODY = frozenset[AdminRole]()  # needs a TOTP step-up first, whatever the role

ID = "00000000-0000-4000-8000-000000000001"

# (method, path, body, allowed roles)
MATRIX: list[tuple[str, str, dict[str, Any] | None, frozenset[AdminRole]]] = [
    # Admin accounts and the audit log
    ("GET", "/api/admin/admins", None, SUPER_ONLY),
    ("POST", "/api/admin/admins", {"email": "n@x.io", "role": "OPS"}, SUPER_ONLY),
    ("PATCH", f"/api/admin/admins/{ID}", {"role": "OPS"}, SUPER_ONLY),
    ("DELETE", f"/api/admin/admins/{ID}", None, SUPER_ONLY),
    ("POST", f"/api/admin/admins/{ID}/reset-totp", None, SUPER_ONLY),
    ("GET", "/api/admin/audit-log", None, ANY),
    # Settings: the scope decides who writes
    ("GET", "/api/admin/settings", None, ANY),
    (
        "PUT",
        "/api/admin/settings/task_runs.retention_days",
        {"value": 30, "reason": "matrix"},
        OPS_ONLY,
    ),
    ("PUT", "/api/admin/settings/invoice.min_amount", {"value": {}, "reason": "matrix"}, MONEY),
    ("GET", "/api/admin/settings/task_runs.retention_days/history", None, ANY),
    # Dashboard and tasks
    ("GET", "/api/admin/dashboard", None, ANY),
    ("GET", "/api/admin/stats", None, ANY),
    ("GET", "/api/admin/task-runs", None, ANY),
    ("GET", "/api/admin/indexers", None, ANY),
    ("GET", "/api/admin/search?q=x", None, ANY),
    ("GET", "/api/admin/outbox", None, ANY),
    ("POST", f"/api/admin/outbox/{ID}/retry", None, OPS_ONLY),
    # Users: OPS acts, everyone reads
    ("GET", "/api/admin/users", None, ANY),
    ("GET", f"/api/admin/users/{ID}", None, ANY),
    ("GET", f"/api/admin/users/{ID}/invoices", None, ANY),
    ("GET", f"/api/admin/users/{ID}/jobs", None, ANY),
    ("GET", f"/api/admin/users/{ID}/sessions", None, ANY),
    ("GET", f"/api/admin/users/{ID}/transactions", None, ANY),
    ("GET", f"/api/admin/users/{ID}/api-keys", None, ANY),
    ("GET", f"/api/admin/users/{ID}/notifications", None, ANY),
    ("GET", f"/api/admin/users/{ID}/wallets", None, ANY),
    ("PATCH", f"/api/admin/users/{ID}/status", {"status": "SUSPENDED"}, OPS_ONLY),
    ("POST", f"/api/admin/users/{ID}/unlock", {"reason": "t"}, OPS_ONLY),
    ("POST", f"/api/admin/users/{ID}/message", {"title": "t", "body": "b"}, OPS_ONLY),
    ("POST", f"/api/admin/users/{ID}/reset-sign-in", {"reason": "t"}, OPS_ONLY),
    # Agents: OPS reviews and suspends, FINANCE sets tiers
    ("GET", "/api/admin/agents", None, ANY),
    ("GET", "/api/admin/agents/pending", None, ANY),
    ("GET", f"/api/admin/agents/{ID}", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/review", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/jobs", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/invoices", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/reviews", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/health", None, ANY),
    ("GET", f"/api/admin/agents/{ID}/payout-addresses", None, ANY),
    ("PATCH", f"/api/admin/agents/{ID}/approve", {}, OPS_ONLY),
    ("PATCH", f"/api/admin/agents/{ID}/reject", {"reason": "t"}, OPS_ONLY),
    ("POST", f"/api/admin/agents/{ID}/suspend", {"reason": "t"}, OPS_ONLY),
    ("POST", f"/api/admin/agents/{ID}/reactivate", {"reason": "t"}, OPS_ONLY),
    ("GET", "/api/admin/tiers", None, ANY),
    ("PUT", f"/api/admin/agents/{ID}/tier", {"tier": "VERIFIED", "reason": "t"}, MONEY),
    ("GET", "/api/admin/tier-reviews", None, ANY),
    ("POST", f"/api/admin/tier-reviews/{ID}/decide", {"approve": True}, MONEY),
    # Sessions and jobs
    ("GET", "/api/admin/sessions", None, ANY),
    ("GET", f"/api/admin/sessions/{ID}", None, ANY),
    ("POST", f"/api/admin/sessions/{ID}/close", {"reason": "t"}, OPS_ONLY),
    ("GET", "/api/admin/jobs", None, ANY),
    ("GET", f"/api/admin/jobs/{ID}", None, ANY),
    # Disputes: notes by anyone, review and resolution by FINANCE
    ("GET", "/api/admin/disputes", None, ANY),
    ("GET", f"/api/admin/disputes/{ID}", None, ANY),
    ("POST", f"/api/admin/disputes/{ID}/notes", {"body": "t"}, ANY),
    ("POST", f"/api/admin/disputes/{ID}/review", {}, MONEY),
    ("POST", f"/api/admin/disputes/{ID}/resolve", {"outcome": "FULL_TO_AGENT", "note": "t"}, MONEY),
    (
        "POST",
        f"/api/admin/disputes/{ID}/resolve/preview",
        {"outcome": "FULL_TO_AGENT", "agentAmount": "1", "userAmount": "0"},
        MONEY,
    ),
    # Money
    ("GET", "/api/admin/invoices", None, ANY),
    ("GET", f"/api/admin/invoices/{ID}", None, ANY),
    ("GET", "/api/admin/deposits", None, MONEY),
    ("GET", f"/api/admin/deposits/{ID}/candidates", None, MONEY),
    ("POST", f"/api/admin/deposits/{ID}/attach", {"invoiceId": ID, "note": "t"}, MONEY),
    ("POST", f"/api/admin/deposits/{ID}/resolve", {"note": "t"}, MONEY),
    ("GET", "/api/admin/network-fees", None, MONEY),
    ("PUT", "/api/admin/network-fees/ARC/USDC", {"amountBase": "1", "reason": "t"}, MONEY),
    ("GET", "/api/admin/transfers", None, MONEY),
    ("POST", f"/api/admin/transfers/{ID}/retry", {}, MONEY),
    ("POST", f"/api/admin/transfers/{ID}/cancel", {}, MONEY),
    ("GET", "/api/admin/withdrawals", None, MONEY),
    ("GET", "/api/admin/platform-wallets", None, MONEY),
    ("GET", "/api/admin/reconciliation", None, MONEY),
    ("GET", "/api/admin/wallets", None, MONEY),
    ("GET", "/api/admin/setup-status", None, ANY),
    ("GET", "/api/admin/market-data", None, ANY),
    # SUPERADMIN only, behind a TOTP step-up (every role gets 403 without one)
    ("POST", "/api/admin/wallets/platform/ARC", None, NOBODY),
    ("POST", "/api/admin/wallets/escrow/ARC", {"count": 1}, NOBODY),
    ("GET", "/api/admin/fees/report", None, ANY),
    ("GET", "/api/admin/refunds", None, ANY),
    ("POST", "/api/admin/gas-funding", {"chain": "ARC", "amount": "1"}, MONEY),
    # Approvals: FINANCE asks, a second SUPERADMIN approves with a TOTP step-up
    ("GET", "/api/admin/approvals", None, ANY),
    ("GET", f"/api/admin/approvals/{ID}", None, ANY),
    ("POST", "/api/admin/approvals", {"kind": "TREASURY_SWEEP"}, MONEY),
    ("POST", f"/api/admin/approvals/{ID}/approve", {}, NOBODY),
    ("POST", f"/api/admin/approvals/{ID}/reject", {"note": "t"}, MONEY),
    ("GET", "/api/admin/treasury-addresses", None, ANY),
    ("POST", "/api/admin/treasury-addresses", {"chain": "ARC", "address": "x"}, SUPER_ONLY),
    ("DELETE", f"/api/admin/treasury-addresses/{ID}", None, SUPER_ONLY),
]


def test_every_admin_route_is_in_the_matrix() -> None:
    missing = []
    for route in app.routes:
        if not (
            isinstance(route, APIRoute)
            and route.path.startswith("/api/admin")
            and not route.path.startswith("/api/admin/auth")
        ):
            continue
        pattern = re.compile("^" + re.sub(r"\\{[^}]+\\}", "[^/]+", re.escape(route.path)) + "$")
        for method in route.methods:
            if not any(m == method and pattern.match(p.split("?")[0]) for m, p, _, _ in MATRIX):
                missing.append(f"{method} {route.path}")
    assert missing == [], f"admin routes missing from MATRIX: {missing}"


@pytest.fixture
async def http(db_session: AsyncSession) -> AsyncIterator[tuple[httpx.AsyncClient, FakeRedis]]:
    fake = FakeRedis()
    redis_module._clients[asyncio.get_running_loop()] = fake  # type: ignore[assignment]

    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_admin_auth] = lambda: AdminAuthService(db_session, fake)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, fake
    app.dependency_overrides.clear()
    redis_module._clients.pop(asyncio.get_running_loop(), None)


async def test_the_role_matrix(
    http: tuple[httpx.AsyncClient, FakeRedis], db_session: AsyncSession
) -> None:
    client, fake = http
    headers = {
        role: (await signed_in_admin(db_session, f"{role.value.lower()}@ops.io", role, fake))[1]
        for role in AdminRole
    }
    await db_session.commit()
    wrong: list[str] = []
    for method, path, body, allowed in MATRIX:
        for role in AdminRole:
            response = await client.request(method, path, json=body, headers=headers[role])
            denied = response.status_code in (401, 403)
            if (role in allowed) == denied:
                wrong.append(f"{role.value} {method} {path}: {response.status_code}")
            await db_session.rollback()
    assert wrong == [], "\n".join(wrong)
