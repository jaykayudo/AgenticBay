"""Phase 12 backend: the analytics leak fix, names and usernames, the account-exists
answer, profile, setting and changing the password, changing the email, sign-in
methods, Google sign-in and linking, payment limits, runtime info, typed routes."""

from __future__ import annotations

import re
import time
import typing
from collections.abc import AsyncIterator, Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import APIRoute
from jose import jwk, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routes.auth.email import get_email_otp_provider
from app.api.routes.auth.oauth import get_google_auth
from app.api.routes.auth.password import get_password_auth
from app.api.routes.me import get_email_change
from app.auth.accounts import create_user, username_base
from app.auth.email_change import EmailChangeService
from app.auth.otp_store import OTPStore
from app.auth.passwords import hash_password
from app.auth.providers import google as google_module
from app.auth.providers.email_otp import EmailOTPProvider
from app.auth.providers.google import GoogleAuthService
from app.auth.providers.password import PasswordAuthService
from app.auth.rate_limiter import OTPSendRateLimiter
from app.auth.session_manager import SessionManager
from app.core.config import settings
from app.main import app
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User
from tests.conftest import make_agent, make_user
from tests.fakes import FakeRedis, RecordingEmailQueue

PASSWORD = "correct horse battery"
CLIENT_ID = "test-client.apps.googleusercontent.com"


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


class FakeGoogle:
    """Google's token endpoint and keys, with ID tokens signed by a test RSA key."""

    def __init__(self) -> None:
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = self.private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.private_pem = pem.decode()
        public_pem = self.private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        key = jwk.construct(public_pem.decode(), "RS256").to_dict()
        self.jwks = {"keys": [{**key, "kid": "k1", "use": "sig", "alg": "RS256"}]}
        self.claims: dict[str, Any] = {}
        self.token_requests: list[dict[str, list[str]]] = []

    def identity(self, **claims: Any) -> None:
        self.claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": "google-sub-1",
            "email": "ada@gmail.com",
            "email_verified": True,
            "given_name": "Ada",
            "family_name": "Lovelace",
            "picture": "https://lh3.example/ada.png",
            "iat": int(time.time()),
            "exp": int(time.time()) + 3600,
            **claims,
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.googleapis.com":
            return httpx.Response(200, json=self.jwks)
        self.token_requests.append(parse_qs(request.content.decode()))
        id_token = jwt.encode(
            self.claims,
            self.private_pem,
            algorithm="RS256",
            headers={"kid": "k1"},
            access_token="google-access",
        )
        return httpx.Response(200, json={"id_token": id_token, "access_token": "google-access"})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    google_module.forget_keys()
    fake = FakeGoogle()
    fake.identity()
    return fake


@pytest.fixture
async def client(
    db_session: AsyncSession, redis: FakeRedis, google: FakeGoogle
) -> AsyncIterator[httpx.AsyncClient]:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_password_auth] = lambda: PasswordAuthService(db_session, redis)
    app.dependency_overrides[get_email_change] = lambda: EmailChangeService(db_session, redis)
    app.dependency_overrides[get_google_auth] = lambda: GoogleAuthService(
        db_session, redis, client_factory=google.client
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


async def bearer(db: AsyncSession, user: User) -> dict[str, str]:
    tokens = await SessionManager(db).issue_tokens(user=user, device_info=None, ip_address=None)
    return {"Authorization": f"Bearer {tokens.access_token}"}


def code_in(emails: RecordingEmailQueue) -> str:
    match = re.search(r"\b(\d{6})\b", emails.messages[-1].text)
    assert match is not None
    return match.group(1)


async def with_password(db: AsyncSession, user: User) -> User:
    db.add(
        UserAuthProvider(
            user_id=user.id,
            provider=AuthProviderType.PASSWORD,
            provider_user_id=user.email,
            provider_email=user.email,
            password_hash=hash_password(PASSWORD),
            provider_data={},
        )
    )
    await db.commit()
    return user


# ── D-91: agent analytics are the owner's only ────────────────────────────────


async def test_agent_analytics_need_the_owner(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    owner = await make_user(db_session)
    other = await make_user(db_session)
    agent = await make_agent(db_session, owner.id)
    await db_session.commit()

    anonymous = await client.get(f"/api/agents/{agent.id}/analytics")
    stranger = await client.get(
        f"/api/agents/{agent.id}/analytics", headers=await bearer(db_session, other)
    )
    mine = await client.get(
        f"/api/agents/{agent.id}/analytics", headers=await bearer(db_session, owner)
    )

    assert anonymous.status_code == 401
    assert stranger.status_code == 404, "another owner's agent isn't confirmed to exist (D-88)"
    assert mine.status_code == 200 and mine.json()["kpis"]["jobs"] == 0


# ── Names and usernames (D-67, D-117) ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("email", "base"),
    [
        ("Ada.Lovelace@x.io", "ada_lovelace"),
        ("a@x.io", "auser"),
        ("j-o+tag@x.io", "j_otag"),
        ("x" * 40 + "@x.io", "x" * 24),
    ],
)
def test_username_base(email: str, base: str) -> None:
    assert username_base(email) == base


async def test_usernames_get_a_number_on_a_clash(db_session: AsyncSession) -> None:
    first = await create_user(db_session, email="sam@one.io", first_name="Sam")
    second = await create_user(db_session, email="sam@two.io")
    third = await create_user(db_session, email="Sam@three.io")

    assert [first.username, second.username, third.username] == ["sam", "sam_2", "sam_3"]
    assert (first.display_name, second.display_name) == ("Sam", None)


async def test_register_with_names_then_verify(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    registered = await client.post(
        "/api/auth/password/register",
        json={
            "email": "grace@x.io",
            "password": PASSWORD,
            "firstName": " Grace ",
            "lastName": "Hopper",
        },
    )
    assert registered.status_code == 202
    verified = await client.post(
        "/api/auth/password/verify-email", json={"email": "grace@x.io", "code": code_in(emails)}
    )

    assert verified.status_code == 200
    assert verified.json()["user"]["first_name"] == "Grace"
    user = await db_session.scalar(select(User).where(User.email == "grace@x.io"))
    assert user is not None
    assert (user.first_name, user.last_name, user.display_name, user.username) == (
        "Grace",
        "Hopper",
        "Grace Hopper",
        "grace",
    )


async def test_register_says_when_an_account_exists(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    await make_user(db_session, email="taken@x.io", email_verified=True)
    await db_session.commit()

    response = await client.post(
        "/api/auth/password/register", json={"email": "Taken@x.io", "password": PASSWORD}
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "EMAIL_TAKEN"
    assert emails.events == [], "no code is sent"


async def test_an_email_code_sign_up_gets_a_username(
    client: httpx.AsyncClient, db_session: AsyncSession, redis: FakeRedis
) -> None:
    store = OTPStore(redis)
    app.dependency_overrides[get_email_otp_provider] = lambda: EmailOTPProvider(
        db=db_session, otp_store=store, rate_limiter=OTPSendRateLimiter(redis)
    )
    await store.store_code("new.person@x.io", "123456")

    response = await client.post(
        "/api/auth/email/verify-otp", json={"email": "new.person@x.io", "code": "123456"}
    )

    body = response.json()["user"]
    assert body["is_new_user"] is True and body["first_name"] is None
    user = await db_session.scalar(select(User).where(User.email == "new.person@x.io"))
    assert user is not None and user.username == "new_person"


# ── Profile (FE-15) ───────────────────────────────────────────────────────────


async def test_profile_read_and_edit(client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="lin@x.io", first_name="Lin")
    taken = await create_user(db_session, email="taken@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    me = await client.get("/api/me", headers=auth)
    edited = await client.patch(
        "/api/me",
        headers=auth,
        json={"lastName": "Clark", "displayName": "Lin C.", "username": "Lin_C"},
    )
    clash = await client.patch("/api/me", headers=auth, json={"username": taken.username})
    bad = await client.patch("/api/me", headers=auth, json={"username": "no spaces"})
    no_first = await client.patch("/api/me", headers=auth, json={"firstName": "  "})

    assert me.json()["username"] == "lin" and me.json()["hasPassword"] is False
    assert edited.status_code == 200
    assert (edited.json()["lastName"], edited.json()["displayName"], edited.json()["username"]) == (
        "Clark",
        "Lin C.",
        "lin_c",
    )
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "USERNAME_TAKEN"
    assert bad.status_code == 422
    assert no_first.status_code == 422


# ── Setting and changing the password (FE-29, D-95) ───────────────────────────


async def test_an_account_without_a_password_sets_one_with_a_code(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="nopass@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    change = await client.post(
        "/api/auth/password/change", headers=auth, json={"new_password": PASSWORD}
    )
    started = await client.post("/api/auth/password/set/start", headers=auth)
    wrong = await client.post(
        "/api/auth/password/set", headers=auth, json={"code": "000000", "new_password": PASSWORD}
    )
    done = await client.post(
        "/api/auth/password/set",
        headers=auth,
        json={"code": code_in(emails), "new_password": PASSWORD},
    )
    again = await client.post("/api/auth/password/set/start", headers=auth)
    login = await client.post(
        "/api/auth/password/login", json={"email": "nopass@x.io", "password": PASSWORD}
    )

    assert change.status_code == 409 and change.json()["detail"]["code"] == "PASSWORD_NOT_SET"
    assert started.status_code == 202 and emails.events[0] == "security_code"
    assert wrong.status_code == 401
    assert done.status_code == 204
    assert again.status_code == 409
    assert login.status_code == 200


# ── Changing the email (FE-17) ────────────────────────────────────────────────


async def test_change_email_with_the_password(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    user = await with_password(db_session, await create_user(db_session, email="old@x.io"))
    await create_user(db_session, email="used@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    wrong = await client.post(
        "/api/me/email/change", headers=auth, json={"newEmail": "new@x.io", "password": "nope"}
    )
    used = await client.post(
        "/api/me/email/change", headers=auth, json={"newEmail": "used@x.io", "password": PASSWORD}
    )
    started = await client.post(
        "/api/me/email/change", headers=auth, json={"newEmail": "New@x.io", "password": PASSWORD}
    )
    code = code_in(emails)
    assert emails.messages[-1].to == ["new@x.io"]
    verified = await client.post(
        "/api/me/email/verify", headers=auth, json={"newEmail": "new@x.io", "code": code}
    )
    login = await client.post(
        "/api/auth/password/login", json={"email": "new@x.io", "password": PASSWORD}
    )

    assert wrong.status_code == 401
    assert used.status_code == 409 and used.json()["detail"]["code"] == "EMAIL_TAKEN"
    assert started.status_code == 202 and started.json()["newEmail"] == "new@x.io"
    assert verified.status_code == 200 and verified.json()["email"] == "new@x.io"
    assert emails.events[-1] == "email_changed" and emails.messages[-1].to == ["old@x.io"]
    assert login.status_code == 200, "the password provider follows the email"


async def test_change_email_without_a_password_confirms_with_a_code(
    client: httpx.AsyncClient, emails: RecordingEmailQueue, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="codeonly@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    missing = await client.post(
        "/api/me/email/change", headers=auth, json={"newEmail": "fresh@x.io"}
    )
    await client.post("/api/me/email/change/code", headers=auth)
    assert emails.messages[-1].to == ["codeonly@x.io"]
    started = await client.post(
        "/api/me/email/change",
        headers=auth,
        json={"newEmail": "fresh@x.io", "code": code_in(emails)},
    )
    verified = await client.post(
        "/api/me/email/verify",
        headers=auth,
        json={"newEmail": "fresh@x.io", "code": code_in(emails)},
    )

    assert missing.status_code == 401
    assert started.status_code == 202
    assert verified.json()["email"] == "fresh@x.io"


# ── Sign-in methods and Google (FE-18, D-68) ──────────────────────────────────


async def google_round_trip(
    client: httpx.AsyncClient, *, intent: str = "signin", headers: dict[str, str] | None = None
) -> httpx.Response:
    started = await client.get(
        "/api/auth/google", params={"intent": intent, "next": "/agents"}, headers=headers or {}
    )
    assert started.status_code == 200, started.text
    query = parse_qs(urlparse(started.json()["auth_url"]).query)
    assert query["code_challenge_method"] == ["S256"] and query["client_id"] == [CLIENT_ID]
    return await client.post(
        "/api/auth/google/callback",
        json={"code": "auth-code", "state": query["state"][0]},
        headers=headers or {},
    )


async def test_google_sign_in_creates_then_finds_the_account(
    client: httpx.AsyncClient, google: FakeGoogle, db_session: AsyncSession
) -> None:
    first = await google_round_trip(client)
    second = await google_round_trip(client)

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["intent"] == "signin" and body["next"] == "/agents" and body["access_token"]
    assert body["user"]["is_new_user"] is True and body["user"]["first_name"] == "Ada"
    assert second.json()["user"]["is_new_user"] is False
    user = await db_session.scalar(select(User).where(User.email == "ada@gmail.com"))
    assert user is not None
    assert (user.display_name, user.avatar_url, user.username) == (
        "Ada Lovelace",
        "https://lh3.example/ada.png",
        "ada",
    )
    assert google.token_requests[0]["code_verifier"], "PKCE verifier sent"


async def test_google_links_to_an_existing_email_and_fills_missing_names(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    existing = await create_user(db_session, email="ada@gmail.com")
    await db_session.commit()

    response = await google_round_trip(client)

    assert response.json()["user"]["id"] == str(existing.id)
    await db_session.refresh(existing)
    assert existing.first_name == "Ada"


async def test_google_refuses_bad_answers(client: httpx.AsyncClient, google: FakeGoogle) -> None:
    reused = await client.post("/api/auth/google/callback", json={"code": "x", "state": "s" * 32})
    google.identity(email_verified=False)
    unverified = await google_round_trip(client)
    google.identity(aud="someone-else")
    wrong_audience = await google_round_trip(client)

    assert reused.json()["detail"]["code"] == "INVALID_STATE"
    assert unverified.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"
    assert wrong_audience.json()["detail"]["code"] == "INVALID_ID_TOKEN"


async def test_link_and_unlink_google(
    client: httpx.AsyncClient, google: FakeGoogle, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="me@x.io")
    other = await create_user(db_session, email="other@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    signed_out = await client.get("/api/auth/google", params={"intent": "link"})
    linked = await google_round_trip(client, intent="link", headers=auth)
    providers = await client.get("/api/me/auth-providers", headers=auth)
    in_use = await google_round_trip(client, intent="link", headers=await bearer(db_session, other))
    unlinked = await client.delete("/api/me/auth-providers/google", headers=auth)

    assert signed_out.status_code == 401
    assert linked.json() == {
        "intent": "link",
        "next": "/agents",
        "linked": True,
        "access_token": None,
        "refresh_token": None,
        "token_type": None,
        "expires_in": None,
        "user": None,
    }
    assert providers.json()["providers"][0]["email"] == "ada@gmail.com"
    assert in_use.status_code == 409 and in_use.json()["detail"]["code"] == "GOOGLE_ACCOUNT_IN_USE"
    assert unlinked.status_code == 204


async def test_google_cant_be_unlinked_when_its_the_last_way_in(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="only@x.io", email_verified=False)
    db_session.add(
        UserAuthProvider(
            user_id=user.id,
            provider=AuthProviderType.GOOGLE,
            provider_user_id="g-1",
            provider_email="only@x.io",
            provider_data={},
        )
    )
    await db_session.commit()

    response = await client.delete(
        "/api/me/auth-providers/google", headers=await bearer(db_session, user)
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LAST_SIGN_IN_METHOD"


# ── Limits (FE-19) ────────────────────────────────────────────────────────────


async def test_auto_pay_caps_cant_exceed_the_limits(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="limits@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    ok = await client.patch(
        "/api/me/limits",
        headers=auth,
        json={
            "perJobLimit": "10",
            "dailyLimit": "50",
            "autoPayEnabled": True,
            "autoPayMaxPerJob": "5",
        },
    )
    over = await client.patch("/api/me/limits", headers=auth, json={"autoPayMaxPerDay": "60"})
    after = await client.get("/api/me/limits", headers=auth)

    assert ok.status_code == 200 and ok.json()["autoPayMaxPerJob"] == "5"
    assert over.status_code == 422 and over.json()["detail"]["code"] == "AUTO_PAY_ABOVE_LIMIT"
    assert after.json()["autoPayMaxPerDay"] is None, "the refused change wasn't kept"


# ── Runtime info (FE-12) ──────────────────────────────────────────────────────


async def test_chains_and_meta(client: httpx.AsyncClient) -> None:
    chains = (await client.get("/api/chains")).json()
    meta = (await client.get("/api/meta")).json()

    arc = next(c for c in chains if c["chain"] == "ARC")
    assert (arc["provider"], arc["logoKey"], arc["simulated"]) == ("SIMULATED", "arc", True)
    assert arc["evmChainId"] is None, "no chain id while simulated"
    assert meta["networkMode"] == settings.NETWORK_MODE.value and meta["version"]


@pytest.mark.parametrize(
    ("google_keys", "github_keys", "expected"),
    [
        (("id", "secret"), ("id", "secret"), ["google", "github"]),
        (("", ""), ("id", "secret"), ["github"]),
        (("id", ""), ("", "secret"), []),
    ],
)
async def test_meta_lists_only_configured_sign_ins(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    google_keys: tuple[str, str],
    github_keys: tuple[str, str],
    expected: list[str],
) -> None:
    for name, (client_id, secret) in (("GOOGLE", google_keys), ("GITHUB", github_keys)):
        monkeypatch.setattr(settings, f"{name}_CLIENT_ID", client_id)
        monkeypatch.setattr(settings, f"{name}_CLIENT_SECRET", secret)

    meta = (await client.get("/api/meta")).json()

    assert meta["signInProviders"] == expected


# ── Typed routes (FE-30) ──────────────────────────────────────────────────────

FRONTEND_PREFIXES = (
    "/api/auth",
    "/api/me",
    "/api/notifications",
    "/api/keys",
    "/api/chains",
    "/api/meta",
)


def _untyped(model: Any) -> bool:
    if model is None:
        return True
    origin = typing.get_origin(model) or model
    if origin in (dict, typing.Any):
        return True
    if origin is list:
        args = typing.get_args(model)
        return not args or _untyped(args[0])
    return False


def test_every_route_the_frontend_uses_so_far_is_typed() -> None:
    untyped = [
        f"{sorted(route.methods)} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith(FRONTEND_PREFIXES)
        and route.status_code != 204
        and getattr(route.response_class, "__name__", "") != "Response"
        and _untyped(route.response_model)
    ]
    assert untyped == []
