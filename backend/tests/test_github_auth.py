"""GitHub sign-in and linking: the shared social flow with GitHub's token and user APIs."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routes.auth.oauth import get_github_auth
from app.auth.accounts import create_user
from app.auth.providers.github import GitHubAuthService, split_name
from app.auth.session_manager import SessionManager
from app.core.config import settings
from app.main import app
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User
from tests.fakes import FakeRedis

CLIENT_ID = "Iv1.test-github-client"


class FakeGitHub:
    """GitHub's token endpoint, `/user` and `/user/emails`."""

    def __init__(self) -> None:
        self.user: dict[str, Any] = {
            "id": 4242,
            "login": "ada",
            "name": "Ada King Lovelace",
            "avatar_url": "https://avatars.example/ada.png",
        }
        self.emails: list[dict[str, Any]] = [
            {"email": "Ada@Example.dev", "primary": True, "verified": True},
            {"email": "other@example.dev", "primary": False, "verified": True},
        ]
        self.token_answer: dict[str, Any] = {"access_token": "gho_test", "token_type": "bearer"}
        self.token_requests: list[dict[str, list[str]]] = []
        self.api_headers: list[httpx.Headers] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "github.com":
            assert request.headers["accept"] == "application/json"
            self.token_requests.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json=self.token_answer)
        self.api_headers.append(request.headers)
        if request.url.path == "/user":
            return httpx.Response(200, json=self.user)
        if request.url.path == "/user/emails":
            return httpx.Response(200, json=self.emails)
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    monkeypatch.setattr(settings, "GITHUB_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "GITHUB_CLIENT_SECRET", "secret")
    return FakeGitHub()


@pytest.fixture
async def client(db_session: AsyncSession, github: FakeGitHub) -> AsyncIterator[httpx.AsyncClient]:
    redis = FakeRedis()

    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db_session

    app.dependency_overrides[get_session] = get_test_session
    app.dependency_overrides[get_github_auth] = lambda: GitHubAuthService(
        db_session, redis, client_factory=github.client
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


async def bearer(db: AsyncSession, user: User) -> dict[str, str]:
    tokens = await SessionManager(db).issue_tokens(user=user, device_info=None, ip_address=None)
    return {"Authorization": f"Bearer {tokens.access_token}"}


async def round_trip(
    client: httpx.AsyncClient, *, intent: str = "signin", headers: dict[str, str] | None = None
) -> httpx.Response:
    started = await client.get(
        "/api/auth/github", params={"intent": intent, "next": "/agents"}, headers=headers or {}
    )
    assert started.status_code == 200, started.text
    url = urlparse(started.json()["auth_url"])
    query = parse_qs(url.query)
    assert url.netloc == "github.com" and query["client_id"] == [CLIENT_ID]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == [f"{settings.FRONTEND_URL.rstrip('/')}/auth/callback/github"]
    assert query["scope"] == ["read:user user:email"]
    return await client.post(
        "/api/auth/github/callback",
        json={"code": "auth-code", "state": query["state"][0]},
        headers=headers or {},
    )


def test_split_name() -> None:
    assert split_name("Ada King Lovelace") == ("Ada", "King Lovelace")
    assert split_name("Ada") == ("Ada", None)
    assert split_name("  ") == (None, None)
    assert split_name(None) == (None, None)


async def test_not_configured(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "GITHUB_CLIENT_SECRET", "")

    response = await client.get("/api/auth/github")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "NOT_CONFIGURED"


async def test_github_sign_in_creates_then_finds_the_account(
    client: httpx.AsyncClient, github: FakeGitHub, db_session: AsyncSession
) -> None:
    first = await round_trip(client)
    second = await round_trip(client)

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["intent"] == "signin" and body["next"] == "/agents" and body["access_token"]
    assert body["user"]["is_new_user"] is True and body["user"]["first_name"] == "Ada"
    assert second.json()["user"]["is_new_user"] is False
    user = await db_session.scalar(select(User).where(User.email == "ada@example.dev"))
    assert user is not None
    assert (user.last_name, user.avatar_url) == ("King Lovelace", "https://avatars.example/ada.png")
    row = await db_session.scalar(
        select(UserAuthProvider).where(UserAuthProvider.provider == AuthProviderType.GITHUB)
    )
    assert row is not None and row.provider_user_id == "4242"
    assert row.provider_data["login"] == "ada"
    assert github.token_requests[0]["code_verifier"], "PKCE verifier sent"
    assert github.api_headers[0]["authorization"] == "Bearer gho_test"


async def test_github_links_to_an_existing_email(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    existing = await create_user(db_session, email="ada@example.dev")
    await db_session.commit()

    response = await round_trip(client)

    assert response.json()["user"]["id"] == str(existing.id)


async def test_github_refuses_bad_answers(client: httpx.AsyncClient, github: FakeGitHub) -> None:
    reused = await client.post("/api/auth/github/callback", json={"code": "x", "state": "s" * 32})
    github.emails[0]["verified"] = False
    unverified = await round_trip(client)
    github.emails = [{"email": "x@y.dev", "primary": False, "verified": True}]
    no_primary = await round_trip(client)
    github.token_answer = {"error": "bad_verification_code"}
    bad_code = await round_trip(client)

    assert reused.json()["detail"]["code"] == "INVALID_STATE"
    assert unverified.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"
    assert no_primary.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"
    assert bad_code.json()["detail"]["code"] == "CODE_REJECTED"


async def test_a_google_state_cant_finish_github(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    started = await client.get("/api/auth/github")
    state = parse_qs(urlparse(started.json()["auth_url"]).query)["state"][0]
    service = app.dependency_overrides[get_github_auth]()
    assert await service.redis.get(f"oauth_state:google:{state}") is None
    assert await service.redis.get(f"oauth_state:github:{state}") is not None


async def test_link_and_unlink_github(client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="me@x.io")
    other = await create_user(db_session, email="other@x.io")
    await db_session.commit()
    auth = await bearer(db_session, user)

    signed_out = await client.get("/api/auth/github", params={"intent": "link"})
    linked = await round_trip(client, intent="link", headers=auth)
    providers = await client.get("/api/me/auth-providers", headers=auth)
    in_use = await round_trip(client, intent="link", headers=await bearer(db_session, other))
    unlinked = await client.delete("/api/me/auth-providers/github", headers=auth)
    again = await client.delete("/api/me/auth-providers/github", headers=auth)

    assert signed_out.status_code == 401
    assert linked.json()["linked"] is True and linked.json()["intent"] == "link"
    assert providers.json()["providers"] == [
        {
            "provider": "github",
            "email": "ada@example.dev",
            "linkedAt": providers.json()["providers"][0]["linkedAt"],
        }
    ]
    assert in_use.status_code == 409 and in_use.json()["detail"]["code"] == "GITHUB_ACCOUNT_IN_USE"
    assert unlinked.status_code == 204
    assert again.status_code == 404


async def test_one_social_provider_can_go_while_another_stays(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, email="only@x.io", email_verified=False)
    for kind, uid in ((AuthProviderType.GOOGLE, "g-1"), (AuthProviderType.GITHUB, "1")):
        db_session.add(
            UserAuthProvider(
                user_id=user.id,
                provider=kind,
                provider_user_id=uid,
                provider_email="only@x.io",
                provider_data={},
            )
        )
    await db_session.commit()
    auth = await bearer(db_session, user)

    first = await client.delete("/api/me/auth-providers/github", headers=auth)
    last = await client.delete("/api/me/auth-providers/google", headers=auth)

    assert first.status_code == 204
    assert last.status_code == 409 and last.json()["detail"]["code"] == "LAST_SIGN_IN_METHOD"
