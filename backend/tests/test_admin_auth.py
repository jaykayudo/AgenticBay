"""Admin sign-in (D-30): password → TOTP → tokens; recovery, refresh, step-up, lockout."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pyotp
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import accounts
from app.admin.auth import AdminAuthService
from app.admin.deps import AdminContext, get_admin_auth, require_step_up
from app.api.deps import get_session
from app.auth.jwt import create_access_token
from app.core.config import settings
from app.main import app
from app.models.admin import AdminRole, AdminUser
from tests.fakes import FakeRedis

PASSWORD = "admin password 123"
API = "/api/admin/auth"


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


def wire(target: FastAPI, db: AsyncSession, redis: FakeRedis) -> None:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db

    target.dependency_overrides[get_session] = get_test_session
    target.dependency_overrides[get_admin_auth] = lambda: AdminAuthService(db, redis)


@pytest.fixture
async def client(db_session: AsyncSession, redis: FakeRedis) -> AsyncIterator[httpx.AsyncClient]:
    wire(app, db_session, redis)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.fixture
async def admin(db_session: AsyncSession) -> AdminUser:
    return await accounts.create_admin(
        db_session,
        email="ops@ops.io",
        password=PASSWORD,
        role=AdminRole.OPS,
        actor_id=None,
        via="cli",
    )


async def mfa_token(client: httpx.AsyncClient, password: str = PASSWORD) -> dict[str, Any]:
    response = await client.post(f"{API}/login", json={"email": "ops@ops.io", "password": password})
    assert response.status_code == 200, response.text
    return response.json()


async def enrol(client: httpx.AsyncClient) -> tuple[pyotp.TOTP, dict[str, Any]]:
    token = (await mfa_token(client))["mfaToken"]
    secret = (await client.post(f"{API}/totp/setup", json={"mfaToken": token})).json()["secret"]
    totp = pyotp.TOTP(secret)
    session = await client.post(f"{API}/totp/verify", json={"mfaToken": token, "code": totp.now()})
    assert session.status_code == 200, session.text
    return totp, session.json()


def next_code(totp: pyotp.TOTP) -> str:
    """The code for the next 30-second step (accepted once, like any fresh code)."""
    return totp.at(time.time() + 30)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_first_sign_in_enrols_totp_and_returns_recovery_codes_once(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    pending = await mfa_token(client)
    assert pending["totpEnrolled"] is False

    totp, session = await enrol(client)

    assert len(session["recoveryCodes"]) == 10 and session["admin"]["totpEnabled"] is True
    me = await client.get(f"{API}/me", headers=bearer(session["accessToken"]))
    assert me.status_code == 200 and me.json()["role"] == "OPS"
    assert admin.totp_secret_encrypted and admin.totp_secret_encrypted.startswith("v1.")

    again = await mfa_token(client)
    assert again["totpEnrolled"] is True
    setup_again = await client.post(f"{API}/totp/setup", json={"mfaToken": again["mfaToken"]})
    second = await client.post(
        f"{API}/totp/verify", json={"mfaToken": again["mfaToken"], "code": next_code(totp)}
    )
    assert setup_again.status_code == 409, "TOTP can't be replaced without a reset"
    assert second.json()["recoveryCodes"] == []


async def test_the_session_cookie_is_http_only_and_strict(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    token = (await mfa_token(client))["mfaToken"]
    secret = (await client.post(f"{API}/totp/setup", json={"mfaToken": token})).json()["secret"]
    response = await client.post(
        f"{API}/totp/verify", json={"mfaToken": token, "code": pyotp.TOTP(secret).now()}
    )
    cookie = response.headers["set-cookie"].lower()
    assert "admin_access=" in cookie and "httponly" in cookie and "samesite=strict" in cookie


async def test_wrong_password_and_lockout(client: httpx.AsyncClient, admin: AdminUser) -> None:
    for _ in range(settings.ADMIN_LOGIN_MAX_FAILURES):
        wrong = await client.post(f"{API}/login", json={"email": "ops@ops.io", "password": "nope"})
        assert wrong.status_code == 401
    locked = await client.post(f"{API}/login", json={"email": "ops@ops.io", "password": PASSWORD})
    assert locked.status_code == 429


async def test_other_tokens_are_not_admin_tokens(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    user_token = create_access_token(
        user_id=uuid.uuid4(), email="u@example.com", role="BUYER", session_id=uuid.uuid4()
    )
    mfa = (await mfa_token(client))["mfaToken"]

    assert (await client.get(f"{API}/me")).status_code == 401
    assert (await client.get(f"{API}/me", headers=bearer(user_token))).status_code == 401
    assert (await client.get(f"{API}/me", headers=bearer(mfa))).status_code == 401


async def test_totp_replay_wrong_codes_and_attempt_limit(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    totp, _ = await enrol(client)
    token = (await mfa_token(client))["mfaToken"]

    replay = await client.post(f"{API}/totp/verify", json={"mfaToken": token, "code": totp.now()})
    assert replay.status_code == 401 and "already used" in replay.json()["detail"]
    for _ in range(4):  # with the replay: five failed attempts, the limit per mfa token
        await client.post(f"{API}/totp/verify", json={"mfaToken": token, "code": "000000"})
    exhausted = await client.post(
        f"{API}/totp/verify", json={"mfaToken": token, "code": next_code(totp)}
    )
    assert exhausted.status_code == 401 and "Too many attempts" in exhausted.json()["detail"]


async def test_recovery_codes_work_once(client: httpx.AsyncClient, admin: AdminUser) -> None:
    _, session = await enrol(client)
    code = session["recoveryCodes"][0]

    first = await client.post(
        f"{API}/recovery", json={"mfaToken": (await mfa_token(client))["mfaToken"], "code": code}
    )
    second = await client.post(
        f"{API}/recovery", json={"mfaToken": (await mfa_token(client))["mfaToken"], "code": code}
    )
    assert first.status_code == 200 and second.status_code == 401


async def test_refresh_rotates_and_reuse_ends_every_session(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    _, session = await enrol(client)

    rotated = await client.post(f"{API}/refresh", json={"refreshToken": session["refreshToken"]})
    assert rotated.status_code == 200
    reused = await client.post(f"{API}/refresh", json={"refreshToken": session["refreshToken"]})
    assert reused.status_code == 401
    me = await client.get(f"{API}/me", headers=bearer(rotated.json()["accessToken"]))
    assert me.status_code == 401, "reuse of a refresh token is treated as theft"


async def test_logout_and_deactivation_cut_access_at_once(
    client: httpx.AsyncClient, admin: AdminUser, db_session: AsyncSession
) -> None:
    totp, first = await enrol(client)
    logout = await client.post(f"{API}/logout", headers=bearer(first["accessToken"]))
    assert logout.status_code == 204
    assert (await client.get(f"{API}/me", headers=bearer(first["accessToken"]))).status_code == 401

    token = (await mfa_token(client))["mfaToken"]
    second = (
        await client.post(f"{API}/totp/verify", json={"mfaToken": token, "code": next_code(totp)})
    ).json()
    await accounts.deactivate(db_session, admin, actor_id=None, via="cli")
    assert (await client.get(f"{API}/me", headers=bearer(second["accessToken"]))).status_code == 401


async def test_step_up_token_is_needed_and_bound_to_the_session(
    client: httpx.AsyncClient, admin: AdminUser, db_session: AsyncSession, redis: FakeRedis
) -> None:
    probe = FastAPI()

    @probe.post("/approve")
    async def approve(context: AdminContext = Depends(require_step_up)) -> dict[str, str]:
        return {"ok": context.admin.email}

    wire(probe, db_session, redis)
    totp, session = await enrol(client)
    headers = bearer(session["accessToken"])

    wrong = await client.post(f"{API}/step-up", json={"code": "000000"}, headers=headers)
    step_up = await client.post(f"{API}/step-up", json={"code": next_code(totp)}, headers=headers)
    assert wrong.status_code == 401 and step_up.status_code == 200

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=probe), base_url="http://t"
    ) as p:
        without = await p.post("/approve", headers=headers)
        with_token = await p.post(
            "/approve", headers={**headers, "X-Admin-Step-Up": step_up.json()["stepUpToken"]}
        )
        as_access = await p.post(
            "/approve", headers={**headers, "X-Admin-Step-Up": session["accessToken"]}
        )
    assert without.status_code == 403 and as_access.status_code == 403
    assert with_token.json() == {"ok": "ops@ops.io"}


async def test_change_password_ends_other_sessions(
    client: httpx.AsyncClient, admin: AdminUser
) -> None:
    totp, first = await enrol(client)
    token = (await mfa_token(client))["mfaToken"]
    second = (
        await client.post(f"{API}/totp/verify", json={"mfaToken": token, "code": next_code(totp)})
    ).json()

    changed = await client.post(
        f"{API}/password",
        json={"currentPassword": PASSWORD, "newPassword": "a new admin password"},
        headers=bearer(second["accessToken"]),
    )

    assert changed.status_code == 204
    assert (await client.get(f"{API}/me", headers=bearer(first["accessToken"]))).status_code == 401
    assert (await client.get(f"{API}/me", headers=bearer(second["accessToken"]))).status_code == 200
    assert (await mfa_token(client, "a new admin password"))["totpEnrolled"] is True
