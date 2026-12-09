"""Email + password sign-in (D-29): register, verify, login, lockout, reset, change."""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routes.auth.password import get_password_auth
from app.auth import passwords
from app.auth.passwords import hash_password, is_breached, verify_password
from app.auth.providers.password import PasswordAuthService
from app.auth.session_manager import SessionManager
from app.core.config import settings
from app.main import app
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.auth_session import AuthSession
from app.models.outbox import OutboxEvent
from app.models.users import User, UserStatus
from tests.conftest import make_user
from tests.fakes import FakeRedis, RecordingEmailQueue

PASSWORD = "correct horse battery"
API = "/api/auth/password"


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def emails() -> RecordingEmailQueue:
    return RecordingEmailQueue().install()


@pytest.fixture
async def client(db_session: AsyncSession, redis: FakeRedis) -> AsyncIterator[httpx.AsyncClient]:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_password_auth] = lambda: PasswordAuthService(db_session, redis)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


def code_in(emails: RecordingEmailQueue) -> str:
    match = re.search(r"\b(\d{6})\b", emails.messages[-1].text)
    assert match is not None
    return match.group(1)


def token_in(emails: RecordingEmailQueue) -> str:
    match = re.search(r"token=([\w-]+)", emails.messages[-1].text)
    assert match is not None
    return match.group(1)


async def outbox_events(db: AsyncSession) -> list[str]:
    return [event.payload["event"] for event in await db.scalars(select(OutboxEvent))]


async def register_and_verify(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, email: str = "new@example.com"
) -> httpx.Response:
    registered = await client.post(f"{API}/register", json={"email": email, "password": PASSWORD})
    assert registered.status_code == 202
    return await client.post(f"{API}/verify-email", json={"email": email, "code": code_in(emails)})


# ── Register and verify ───────────────────────────────────────────────────────


async def test_register_creates_the_account_only_after_verification(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    registered = await client.post(
        f"{API}/register", json={"email": " New@Example.com ", "password": PASSWORD}
    )
    assert registered.json()["email"] == "new@example.com"
    assert emails.events == ["email_verification"]
    assert await db_session.scalar(select(User)) is None, "no account before the code"

    verified = await client.post(
        f"{API}/verify-email", json={"email": "new@example.com", "code": code_in(emails)}
    )

    assert verified.status_code == 200
    body = verified.json()
    assert body["access_token"] and body["user"]["is_new_user"] is True
    user = await db_session.scalar(select(User))
    assert user is not None and user.email_verified
    provider = await db_session.scalar(select(UserAuthProvider))
    assert provider is not None and provider.provider == AuthProviderType.PASSWORD
    assert provider.password_hash and provider.password_hash.startswith("$argon2id$")
    assert await outbox_events(db_session) == ["welcome"]


async def test_wrong_code_is_rejected(
    client: httpx.AsyncClient, emails: RecordingEmailQueue
) -> None:
    await client.post(f"{API}/register", json={"email": "a@example.com", "password": PASSWORD})
    wrong = await client.post(
        f"{API}/verify-email", json={"email": "a@example.com", "code": "000000"}
    )
    assert wrong.status_code == 401


async def test_a_sign_in_code_cannot_verify_a_registration(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, redis: FakeRedis
) -> None:
    await client.post(f"{API}/register", json={"email": "a@example.com", "password": PASSWORD})
    assert any(key.startswith("pwverify:") for key in redis.values)
    assert not any(key.startswith("otp:") for key in redis.values)


async def test_registering_an_existing_account_is_refused(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    """D-116: say plainly that the account exists; it adds a password with "set" (D-95)."""
    await make_user(db_session, email="old@example.com", email_verified=True)

    response = await client.post(
        f"{API}/register", json={"email": "old@example.com", "password": PASSWORD}
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "EMAIL_TAKEN"
    assert emails.events == []


async def test_registering_an_unverified_account_links_the_password(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    existing = await make_user(db_session, email="old@example.com", email_verified=False)

    verified = await register_and_verify(client, emails, "old@example.com")

    assert verified.json()["user"]["is_new_user"] is False
    assert verified.json()["user"]["id"] == str(existing.id)
    assert await outbox_events(db_session) == [], "no welcome, nothing replaced"


@pytest.mark.parametrize(
    ("password", "message"),
    [("short", "at least"), ("new@example.com", "email address"), ("x" * 129, "at most")],
)
async def test_password_policy(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, password: str, message: str
) -> None:
    response = await client.post(
        f"{API}/register", json={"email": "new@example.com", "password": password}
    )
    assert response.status_code == 422 and message in response.json()["detail"]
    assert emails.events == []


async def test_breached_passwords_are_rejected(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breached(password: str) -> bool:
        return True

    monkeypatch.setattr(settings, "PASSWORD_BREACH_CHECK_ENABLED", True)
    monkeypatch.setattr(passwords, "is_breached", breached)
    response = await client.post(
        f"{API}/register", json={"email": "a@example.com", "password": PASSWORD}
    )
    assert response.status_code == 422 and "breach" in response.json()["detail"]


# ── Login and lockout ─────────────────────────────────────────────────────────


async def test_login_wrong_password_and_unknown_email_look_the_same(
    client: httpx.AsyncClient, emails: RecordingEmailQueue
) -> None:
    await register_and_verify(client, emails)

    ok = await client.post(f"{API}/login", json={"email": "new@example.com", "password": PASSWORD})
    wrong = await client.post(f"{API}/login", json={"email": "new@example.com", "password": "nope"})
    unknown = await client.post(
        f"{API}/login", json={"email": "who@example.com", "password": "nope"}
    )

    assert ok.status_code == 200 and ok.json()["access_token"]
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_lockout_after_max_failures_blocks_even_the_right_password(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, redis: FakeRedis
) -> None:
    await register_and_verify(client, emails)
    for _ in range(settings.LOGIN_MAX_FAILURES):
        await client.post(f"{API}/login", json={"email": "new@example.com", "password": "wrong"})

    locked = await client.post(
        f"{API}/login", json={"email": "new@example.com", "password": PASSWORD}
    )

    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) == settings.LOGIN_LOCKOUT_SECONDS
    await redis.delete("login_lock:new@example.com")  # the lock expires
    unlocked = await client.post(
        f"{API}/login", json={"email": "new@example.com", "password": PASSWORD}
    )
    assert unlocked.status_code == 200


async def test_too_many_attempts_from_one_ip(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "LOGIN_IP_MAX_ATTEMPTS", 2)
    statuses = [
        (
            await client.post(f"{API}/login", json={"email": f"{n}@example.com", "password": "x"})
        ).status_code
        for n in range(3)
    ]
    assert statuses == [401, 401, 429]


async def test_successful_sign_ins_do_not_count_toward_the_ip_limit(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    await register_and_verify(client, emails)
    monkeypatch.setattr(settings, "LOGIN_IP_MAX_ATTEMPTS", 2)
    statuses = [
        (
            await client.post(
                f"{API}/login", json={"email": "new@example.com", "password": PASSWORD}
            )
        ).status_code
        for _ in range(4)
    ]
    assert statuses == [200, 200, 200, 200]


async def test_suspended_account_cannot_sign_in(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    await register_and_verify(client, emails)
    user = await db_session.scalar(select(User))
    assert user is not None
    user.status = UserStatus.SUSPENDED
    response = await client.post(
        f"{API}/login", json={"email": "new@example.com", "password": PASSWORD}
    )
    assert response.status_code == 403


# ── Reset ─────────────────────────────────────────────────────────────────────


async def test_forgot_password_for_unknown_email_reveals_nothing(
    client: httpx.AsyncClient, emails: RecordingEmailQueue
) -> None:
    response = await client.post(f"{API}/forgot", json={"email": "who@example.com"})
    assert response.status_code == 202 and emails.events == []


async def test_reset_flow(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    await register_and_verify(client, emails)
    await client.post(f"{API}/forgot", json={"email": "new@example.com"})
    assert emails.events[-1] == "password_reset"
    assert f"{settings.FRONTEND_URL}/reset-password?token=" in emails.messages[-1].text
    token = token_in(emails)

    reset = await client.post(
        f"{API}/reset", json={"token": token, "new_password": "a brand new secret"}
    )
    reused = await client.post(
        f"{API}/reset", json={"token": token, "new_password": "another new secret"}
    )

    assert reset.status_code == 204 and reused.status_code == 400
    sessions = list(await db_session.scalars(select(AuthSession)))
    assert sessions and not any(session.is_active for session in sessions), "signed out everywhere"
    old = await client.post(f"{API}/login", json={"email": "new@example.com", "password": PASSWORD})
    new = await client.post(
        f"{API}/login", json={"email": "new@example.com", "password": "a brand new secret"}
    )
    assert old.status_code == 401 and new.status_code == 200
    assert "password_changed" in await outbox_events(db_session)


# ── Change ────────────────────────────────────────────────────────────────────


async def test_change_password_keeps_this_session_and_signs_out_others(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    first = (await register_and_verify(client, emails)).json()
    second = (
        await client.post(f"{API}/login", json={"email": "new@example.com", "password": PASSWORD})
    ).json()
    auth = {"Authorization": f"Bearer {second['access_token']}"}

    wrong = await client.post(
        f"{API}/change", json={"current_password": "nope", "new_password": "x" * 12}, headers=auth
    )
    changed = await client.post(
        f"{API}/change",
        json={"current_password": PASSWORD, "new_password": "a brand new secret"},
        headers=auth,
    )

    assert wrong.status_code == 401 and changed.status_code == 204
    sessions = {session.is_active for session in await db_session.scalars(select(AuthSession))}
    assert sessions == {True, False}, "the current session stays, the other is revoked"
    assert first["access_token"] != second["access_token"]


async def test_change_needs_an_existing_password(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    """A session alone can't set the first password: that's the email-code flow (D-95)."""
    user = await make_user(db_session, email="otp@example.com", email_verified=True)
    tokens = await SessionManager(db_session).issue_tokens(
        user=user, device_info=None, ip_address=None
    )
    response = await client.post(
        f"{API}/change",
        json={"new_password": "a brand new secret"},
        headers={"Authorization": f"Bearer {tokens.access_token}"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "PASSWORD_NOT_SET"


# ── Hashing and the breach check ──────────────────────────────────────────────


def test_hash_and_verify() -> None:
    digest = hash_password(PASSWORD)
    assert verify_password(digest, PASSWORD)
    assert not verify_password(digest, "other")
    assert not verify_password(None, PASSWORD)
    assert not verify_password("not-a-hash", PASSWORD)


async def test_breach_check_sends_only_the_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    digest = hashlib.sha1(b"hunter2", usedforsecurity=False).hexdigest().upper()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=f"0000000000000000000000000000000000A:0\n{digest[5:]}:42\n")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        passwords.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )

    assert await is_breached("hunter2") is True
    assert requests[0].url.path == f"/range/{digest[:5]}"
    assert requests[0].headers["Add-Padding"] == "true"


async def test_breach_check_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        passwords.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    assert await is_breached("anything") is False
