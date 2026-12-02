"""Newsletter double opt-in (Phase 13, FE-01, D-69) and the /health move (D-106)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routes.newsletter import get_newsletter
from app.core.config import settings
from app.main import app
from app.models.newsletter import NewsletterStatus, NewsletterSubscriber
from app.newsletter.service import IP_LIMIT, NewsletterService, unsubscribe_token
from tests.fakes import FakeRedis, RecordingEmailQueue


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
    app.dependency_overrides[get_newsletter] = lambda: NewsletterService(db_session, redis)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


def link(emails: RecordingEmailQueue, path: str) -> str:
    match = re.search(rf"{re.escape(path)}\?token=([\w\-]+)", emails.messages[-1].text)
    assert match is not None, emails.messages[-1].text
    return match.group(1)


async def subscriber(db: AsyncSession, email: str) -> NewsletterSubscriber:
    row = await db.scalar(select(NewsletterSubscriber).where(NewsletterSubscriber.email == email))
    assert row is not None
    return row


async def test_subscribe_sends_a_confirm_email_and_the_link_confirms(
    client: httpx.AsyncClient, db_session: AsyncSession, emails: RecordingEmailQueue
) -> None:
    response = await client.post(
        "/api/newsletter/subscribe", json={"email": " Ada@Example.com ", "source": "footer"}
    )
    assert response.status_code == 202
    assert emails.events == ["newsletter_confirm"]
    assert emails.messages[-1].to == ["ada@example.com"]
    row = await subscriber(db_session, "ada@example.com")
    assert (row.status, row.source) == (NewsletterStatus.PENDING, "footer")
    # Only hashes are stored
    token = link(emails, "/newsletter/confirm")
    assert token not in (row.confirm_token_hash, row.unsubscribe_token_hash)
    assert emails.messages[-1].text.count(settings.FRONTEND_URL.rstrip("/")) == 2

    confirmed = await client.get("/api/newsletter/confirm", params={"token": token})
    assert confirmed.json() == {"status": "confirmed"}
    await db_session.refresh(row)
    assert row.status == NewsletterStatus.CONFIRMED and row.confirmed_at is not None
    # The link works once
    again = await client.get("/api/newsletter/confirm", params={"token": token})
    assert again.status_code == 400 and again.json()["detail"]["code"] == "INVALID_TOKEN"


async def test_a_confirmed_address_gets_no_more_email_and_the_answer_is_the_same(
    client: httpx.AsyncClient, emails: RecordingEmailQueue
) -> None:
    await client.post("/api/newsletter/subscribe", json={"email": "ada@example.com"})
    await client.get(
        "/api/newsletter/confirm", params={"token": link(emails, "/newsletter/confirm")}
    )
    response = await client.post("/api/newsletter/subscribe", json={"email": "ada@example.com"})
    assert response.status_code == 202
    assert emails.events == ["newsletter_confirm"]


async def test_unsubscribe_link_works_and_resubscribing_starts_over(
    client: httpx.AsyncClient, db_session: AsyncSession, emails: RecordingEmailQueue
) -> None:
    await client.post("/api/newsletter/subscribe", json={"email": "ada@example.com"})
    token = link(emails, "/newsletter/unsubscribe")
    row = await subscriber(db_session, "ada@example.com")
    assert token == unsubscribe_token(row.id)  # stable across emails

    gone = await client.post("/api/newsletter/unsubscribe", json={"token": token})
    assert gone.json() == {"status": "unsubscribed"}
    await db_session.refresh(row)
    assert row.status == NewsletterStatus.UNSUBSCRIBED and row.unsubscribed_at is not None
    # Idempotent
    assert (await client.post("/api/newsletter/unsubscribe", json={"token": token})).is_success

    await client.post("/api/newsletter/subscribe", json={"email": "ada@example.com"})
    await db_session.refresh(row)
    assert row.status == NewsletterStatus.PENDING
    assert len(emails.events) == 2
    bad = await client.post("/api/newsletter/unsubscribe", json={"token": "x" * 32})
    assert bad.status_code == 400


async def test_repeated_subscribes_stop_at_the_email_rate_limit(
    client: httpx.AsyncClient, emails: RecordingEmailQueue
) -> None:
    for _ in range(settings.EMAIL_OTP_RATE_LIMIT_MAX_REQUESTS + 3):
        response = await client.post("/api/newsletter/subscribe", json={"email": "ada@example.com"})
        assert response.status_code == 202
    assert len(emails.events) == settings.EMAIL_OTP_RATE_LIMIT_MAX_REQUESTS


async def test_one_ip_is_limited(client: httpx.AsyncClient, emails: RecordingEmailQueue) -> None:
    headers = {"X-Forwarded-For": "203.0.113.9"}
    for i in range(IP_LIMIT):
        ok = await client.post(
            "/api/newsletter/subscribe", json={"email": f"u{i}@example.com"}, headers=headers
        )
        assert ok.status_code == 202
    limited = await client.post(
        "/api/newsletter/subscribe", json={"email": "late@example.com"}, headers=headers
    )
    assert limited.status_code == 429
    assert limited.headers["Retry-After"]


async def test_invalid_email_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/newsletter/subscribe", json={"email": "not-an-email"})
    assert response.status_code == 422


async def test_health_moved_out_of_api_v1(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health")).json() == {"status": "ok"}
    assert (await client.get("/api/v1/health")).status_code == 404
    assert (await client.get("/api/v1/marketplace/stats")).status_code == 404
