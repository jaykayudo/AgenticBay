"""Phase 8 endpoints: wallets, limits, paying invoices, refund addresses, admin transfers,
and the user agent's pay_invoice tool."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.user_agent.tools.session_tools import PayInvoiceTool
from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.jobs import Job
from app.models.transfers import Transfer, TransferStatus
from app.models.users import User
from app.payments.core.enums import Chain
from app.payments.providers.simulated import state
from tests.admin_helpers import admin_client, signed_in_admin
from tests.test_payments.conftest import make_job
from tests.test_payments.test_transfers_and_wallets import buyer, funded_wallet, issue

Factory = async_sessionmaker[AsyncSession]
OUTSIDE = "0x" + "55" * 20


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
async def client(
    factory: Factory, db: AsyncSession
) -> AsyncIterator[tuple[httpx.AsyncClient, Job, User]]:
    job = await make_job(db, price="2")
    user = await buyer(factory, job)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    async def caller() -> User:
        async with factory() as s:
            fresh = await s.get(User, job.buyer_id)
            assert fresh is not None
            return fresh

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = caller
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as http:
        yield http, job, user


async def test_wallet_lifecycle_over_the_api(
    factory: Factory, client: tuple[httpx.AsyncClient, Job, User]
) -> None:
    http, _, _ = client

    created = await http.post("/api/wallets/platform", json={"chain": "SOLANA"})
    again = await http.post("/api/wallets/platform", json={"chain": "SOLANA"})
    wallet = created.json()
    assert created.status_code == 201 and again.status_code == 409
    assert wallet["activationStatus"] == "AWAITING_FUNDING" and wallet["gas"]["low"] is True

    async with factory() as db:
        await state.fund(db, Chain.SOLANA, wallet["address"], "SOL", 100_000_000)
        await state.fund(db, Chain.SOLANA, wallet["address"], "USDC", 3_000_000)
        await db.commit()
    refreshed = await http.post(f"/api/wallets/platform/{wallet['id']}/refresh")
    too_soon = await http.post(f"/api/wallets/platform/{wallet['id']}/refresh")
    body = refreshed.json()
    assert body["activationStatus"] == "ACTIVE" and body["spendable"] == "3"
    assert body["gas"] == {"token": "SOL", "balance": "0.1", "minimum": "0.001", "low": False}
    assert too_soon.status_code == 429

    destination = "11111111111111111111111111111112"
    async with factory() as db:  # the destination's USDC account must exist
        await state.balance_row(db, Chain.SOLANA, destination, "USDC", create=True)
        await db.commit()
    out = await http.post(
        f"/api/wallets/platform/{wallet['id']}/withdraw",
        json={"toAddress": destination, "amount": "1.5"},
    )
    listed = await http.get("/api/wallets")
    history = await http.get(f"/api/wallets/platform/{wallet['id']}/transfers")
    assert out.status_code == 202 and out.json()["kind"] == "WITHDRAWAL"
    assert listed.json()["platform"][0]["spendable"] == "1.5", "the hold counts at once"
    assert [t["status"] for t in history.json()] == ["PENDING"]


async def test_limits_over_the_api(client: tuple[httpx.AsyncClient, Job, User]) -> None:
    http, _, _ = client

    updated = await http.patch(
        "/api/me/limits",
        json={"dailyLimit": "50", "confirmAbove": "5", "autoPayEnabled": True, "perJobLimit": None},
    )
    bad = await http.patch("/api/me/limits", json={"dailyLimit": "-1"})
    read = await http.get("/api/me/limits")

    assert updated.status_code == 200 and bad.status_code == 422
    assert read.json() == {
        "perJobLimit": None,
        "dailyLimit": "50",
        "confirmAbove": "5",
        "autoPayEnabled": True,
        "autoPayMaxPerJob": None,
        "autoPayMaxPerDay": None,
    }


async def test_paying_and_confirming_a_refund_address_over_the_api(
    factory: Factory, client: tuple[httpx.AsyncClient, Job, User]
) -> None:
    http, job, user = client
    await funded_wallet(factory, user)
    created = await issue(factory, job, "2")

    request = await http.get(f"/api/invoices/{created.invoice.id}/payment-request")
    paid = await http.post(f"/api/invoices/{created.invoice.id}/pay")
    refund = await http.put(
        f"/api/invoices/{created.invoice.id}/refund-address", json={"address": OUTSIDE.lower()}
    )

    assert request.json()["amount"] == "2" and request.json()["qr"].startswith("ethereum:")
    assert paid.status_code == 202 and paid.json()["status"] == "SUBMITTED"
    body = refund.json()
    assert (body["refundAddress"], body["refundAddressSource"]) == (OUTSIDE, "CONFIRMED")


@pytest.mark.parametrize(
    ("role", "allowed"),
    [(AdminRole.SUPERADMIN, True), (AdminRole.FINANCE, True), (AdminRole.OPS, False)],
)
async def test_the_transfer_queue_is_for_money_roles(
    factory: Factory, db: AsyncSession, role: AdminRole, allowed: bool
) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user)
    async with factory() as db2:
        from app.payments.platform_wallets import withdraw  # noqa: PLC0415

        transfer = await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="1")
        transfer.status = TransferStatus.FAILED
        await db2.commit()
    _, headers = await signed_in_admin(db, "a@ops.io", role)
    async with admin_client(db) as http:
        queue = await http.get("/api/admin/transfers", params={"status": "FAILED"}, headers=headers)
        cancelled = await http.post(
            f"/api/admin/transfers/{transfer.id}/cancel",
            json={"reason": "duplicate"},
            headers=headers,
        )
        user_view = await http.get(f"/api/admin/users/{user.id}/wallets", headers=headers)

    assert user_view.status_code == 200 and len(user_view.json()["platform"]) == 1
    if not allowed:
        assert (queue.status_code, cancelled.status_code) == (403, 403)
        return
    assert [t["id"] for t in queue.json()] == [str(transfer.id)]
    assert cancelled.json()["status"] == "CANCELLED"
    actions = [a.action for a in await db.scalars(select(AdminAuditLog))]
    assert "transfer.cancel" in actions


class _Agent:
    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        self.state: Any = None
        self.sent: list[dict[str, Any]] = []

        class _WS:
            async def send(inner, payload: dict[str, Any]) -> None:  # noqa: N805
                self.sent.append(payload)

        self.user_ws = _WS()


async def test_the_pay_invoice_tool_asks_the_user_above_limits(
    factory: Factory, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.agents.user_agent.tools.session_tools as tools  # noqa: PLC0415

    monkeypatch.setattr(tools, "AsyncSessionLocal", factory)
    job = await make_job(db)
    user = await buyer(factory, job)
    await funded_wallet(factory, user)
    created = await issue(factory, job)
    agent = _Agent(str(user.id))

    result = await PayInvoiceTool(agent).execute({"invoice_id": str(created.invoice.id)})  # type: ignore[arg-type]

    assert result["status"] == "needs_user_confirmation"
    assert agent.sent[0]["type"] == "PAYMENT_CONFIRMATION_REQUIRED"
    async with factory() as db2:
        assert list(await db2.scalars(select(Transfer))) == [], "nothing moved"


async def test_wallets_show_usd_next_to_native_balances_and_prices_are_readable(
    factory: Factory,
    client: tuple[httpx.AsyncClient, Job, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415
    from decimal import Decimal  # noqa: PLC0415

    from app.core.config import settings  # noqa: PLC0415
    from app.market_data import cache as market_cache  # noqa: PLC0415
    from app.market_data.base import UsdQuote  # noqa: PLC0415

    http, _, _ = client
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "fixed")
    wallet = (await http.post("/api/wallets/platform", json={"chain": "SOLANA"})).json()
    async with factory() as db:
        await state.fund(db, Chain.SOLANA, wallet["address"], "SOL", 100_000_000)  # 0.1 SOL
        await db.commit()
    await http.post(f"/api/wallets/platform/{wallet['id']}/refresh")

    unpriced = (await http.get("/api/wallets")).json()["platform"][0]
    now = datetime.now(UTC)
    await market_cache.write_quotes(
        {a: UsdQuote(a, Decimal(p), now, now, "fixed") for a, p in (("SOL", "63"), ("USDC", "1"))}
    )
    priced = (await http.get("/api/wallets")).json()["platform"][0]
    prices = (await http.get("/api/market/prices")).json()

    assert unpriced["usdHints"] == {} and unpriced["attribution"] is None
    assert priced["usdHints"] == {"SOL": "6.30"}, "USDC needs no hint"
    assert priced["attribution"] == "Data provided by CoinMarketCap.com"
    assert {p["asset"]: p["usd"] for p in prices["prices"]} == {"SOL": "63", "USDC": "1"}
    assert prices["available"] is True and prices["attributionUrl"] == "https://coinmarketcap.com/"
