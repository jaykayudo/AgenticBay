"""Phase 15 wallets: the merged history (FE-13), withdrawal memos (FE-31) and the
withdraw form's live checks."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.core.platform_settings import WALLETS_WITHDRAW_DAILY_LIMIT, platform_settings
from app.dashboard.common import Page
from app.dashboard.wallet_history import wallet_history
from app.main import app
from app.models.deposits import ChainDeposit, DepositConfirmation, DepositMatchStatus, DepositSource
from app.models.jobs import Job
from app.models.payments import SimTransfer
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.user_wallets import UserPlatformWallet
from app.models.users import User
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain
from app.payments.pay import PaymentActor
from app.payments.platform_wallets import WalletError, withdraw, withdrawal_memo
from app.payments.providers.simulated import state
from tests.test_payments.conftest import make_job
from tests.test_payments.test_transfers_and_wallets import (
    buyer,
    funded_wallet,
    issue,
    pay,
    settle_and_index,
)

Factory = async_sessionmaker[AsyncSession]
OUTSIDE = "0x" + "55" * 20
SENDER = "0x" + "66" * 20


async def history(factory: Factory, wallet: UserPlatformWallet, **kw: object) -> dict:
    async with factory() as db:
        row = await db.get(UserPlatformWallet, wallet.id)
        assert row is not None
        page = kw.pop("page", Page(1, 20))
        return await wallet_history(db, row, page, **kw)  # type: ignore[arg-type]


async def topup(factory: Factory, wallet: UserPlatformWallet, amount: int) -> None:
    async with factory() as db:
        await state.record_transfer(
            db,
            chain=Chain.ARC,
            from_address=SENDER,
            to_address=wallet.custody_wallet.address,
            to_ref="",
            token="USDC",
            amount=amount,
            external=True,
        )
        await db.commit()
    await settle_and_index(factory)


# ── History (FE-13) ──────────────────────────────────────────────────────────


async def test_the_history_merges_topups_payments_withdrawals_and_refunds(
    factory: Factory, db: AsyncSession
) -> None:
    job = await make_job(db, price="2")
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user, usdc=0)
    await topup(factory, wallet, 9_000_000)
    created = await issue(factory, job, "2")
    await pay(factory, user, created.invoice.id, PaymentActor.USER_UI)
    await settle_and_index(factory)
    async with factory() as db2:
        await withdraw(db2, user, wallet.id, to_address=OUTSIDE, amount="1")
        # A refund of an earlier invoice into this wallet, and its landing on chain
        db2.add(
            Transfer(
                kind=TransferKind.REFUND,
                chain=Chain.ARC,
                token="USDC",
                from_custody_wallet_id=wallet.custody_wallet_id,
                to_address=wallet.custody_wallet.address,
                amount_base=Decimal(500_000),
                status=TransferStatus.CONFIRMED,
                idempotency_key=f"refund:{uuid.uuid4()}",
                tx_hash="0xrefundhash",
                invoice_id=created.invoice.id,
                created_at=datetime.now(UTC) + timedelta(seconds=5),
                confirmed_at=datetime.now(UTC) + timedelta(seconds=5),
            )
        )
        db2.add(
            ChainDeposit(
                chain=Chain.ARC,
                token="USDC",
                tx_hash="0xrefundhash",
                to_address=wallet.custody_wallet.address,
                from_address=OUTSIDE,
                amount_base=Decimal(500_000),
                block_time=datetime.now(UTC) + timedelta(seconds=5),
                source=DepositSource.SIMULATED,
                confirmation=DepositConfirmation.FINAL,
                match_status=DepositMatchStatus.TOPUP,
            )
        )
        await db2.commit()

    everything = await history(factory, wallet)
    types = [i["type"] for i in everything["items"]]
    by_type = {i["type"]: i for i in everything["items"]}

    assert sorted(types) == ["deposit", "payment", "refund", "withdrawal"], (
        "the refund's landing isn't listed twice"
    )
    assert types[0] == "refund", "newest first"
    assert everything["meta"]["total"] == 4
    assert by_type["deposit"] | {"id": "", "txHash": "", "explorerUrl": "", "at": ""} == {
        "id": "",
        "type": "deposit",
        "direction": "in",
        "amount": "9",
        "token": "USDC",
        "status": "CONFIRMED",
        "counterparty": SENDER,
        "toRef": None,
        "txHash": "",
        "explorerUrl": "",
        "invoiceId": None,
        "jobId": None,
        "at": "",
    }
    assert by_type["payment"]["invoiceId"] == str(created.invoice.id)
    assert by_type["payment"]["jobId"] == str(job.id)
    assert (by_type["payment"]["direction"], by_type["payment"]["amount"]) == ("out", "2")
    assert (by_type["withdrawal"]["counterparty"], by_type["withdrawal"]["status"]) == (
        OUTSIDE,
        "PENDING",
    )
    assert (by_type["refund"]["direction"], by_type["refund"]["amount"]) == ("in", "0.5")

    refunds = await history(factory, wallet, kind="refund")
    second = await history(factory, wallet, page=Page(2, 3))
    assert [i["type"] for i in refunds["items"]] == ["refund"]
    assert refunds["meta"]["total"] == 1
    assert [i["id"] for i in second["items"]] == [everything["items"][3]["id"]]
    assert second["meta"] == {"total": 4, "page": 2, "pageSize": 3, "hasNext": False}


# ── Memos (FE-31) ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("chain", "memo", "result"),
    [
        (Chain.STELLAR, None, None),
        (Chain.STELLAR, " ", None),
        (Chain.STELLAR, "00042", "42"),
        (Chain.STELLAR, "18446744073709551615", "18446744073709551615"),
        (Chain.STELLAR, "18446744073709551616", "INVALID_MEMO"),
        (Chain.STELLAR, "exchange ref 7", "exchange ref 7"),
        (Chain.STELLAR, "x" * 29, "INVALID_MEMO"),
        (Chain.STELLAR, "é" * 15, "INVALID_MEMO"),  # 30 bytes
        (Chain.ARC, "123", "MEMO_NOT_SUPPORTED"),
        (Chain.SOLANA, "abc", "MEMO_NOT_SUPPORTED"),
    ],
)
def test_memos_are_checked(chain: Chain, memo: str | None, result: str | None) -> None:
    if result in {"INVALID_MEMO", "MEMO_NOT_SUPPORTED"}:
        with pytest.raises(WalletError) as caught:
            withdrawal_memo(chain, memo)
        assert caught.value.code == result
    else:
        assert withdrawal_memo(chain, memo) == result


async def test_a_stellar_withdrawal_sends_its_memo(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user, Chain.STELLAR)
    destination = stellar_address(b"\x21" * 32)
    async with factory() as db2:  # the destination exists and trusts USDC
        await state.fund(db2, Chain.STELLAR, destination, "XLM", 10_000_000)
        await state.balance_row(db2, Chain.STELLAR, destination, "USDC", create=True)
        await db2.commit()
    async with factory() as db2:
        sent = await withdraw(
            db2, user, wallet.id, to_address=destination, amount="1", to_ref="exchange-77"
        )
        await db2.commit()
    await settle_and_index(factory, Chain.STELLAR)

    async with factory() as db2:
        row = await db2.get(Transfer, sent.id)
        landed = await db2.scalar(
            select(SimTransfer).where(
                SimTransfer.to_address == destination, SimTransfer.token == "USDC"
            )
        )
    assert row is not None and (row.status, row.to_ref) == (TransferStatus.CONFIRMED, "exchange-77")
    assert landed is not None and landed.to_ref == "exchange-77"


# ── The withdraw form's checks, over the API ─────────────────────────────────


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
async def client(
    factory: Factory, db: AsyncSession
) -> AsyncIterator[tuple[httpx.AsyncClient, User]]:
    job: Job = await make_job(db)
    user = await buyer(factory, job)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    async def caller() -> User:
        async with factory() as s:
            fresh = await s.get(User, user.id)
            assert fresh is not None
            return fresh

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = caller
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as http:
        yield http, user


async def test_withdraw_checks_and_refusals_over_the_api(
    factory: Factory, db: AsyncSession, client: tuple[httpx.AsyncClient, User]
) -> None:
    http, user = client
    await platform_settings.set(
        db, WALLETS_WITHDRAW_DAILY_LIMIT, {"ARC": {"USDC": "50000000"}}, reason="t"
    )
    wallet = await funded_wallet(factory, user)
    url = f"/api/wallets/platform/{wallet.id}"

    await http.post(f"{url}/withdraw", json={"toAddress": OUTSIDE, "amount": "2"})
    check = await http.post(f"{url}/withdraw/check", json={"toAddress": OUTSIDE})
    bad_address = await http.post(f"{url}/withdraw/check", json={"toAddress": "0x12"})
    over_limit = await http.post(f"{url}/withdraw", json={"toAddress": OUTSIDE, "amount": "49"})
    over_spendable = await http.post(f"{url}/withdraw", json={"toAddress": OUTSIDE, "amount": "9"})
    memo_on_arc = await http.post(
        f"{url}/withdraw", json={"toAddress": OUTSIDE, "amount": "1", "toRef": "123"}
    )
    transactions = await http.get(f"{url}/transactions", params={"type": "withdrawal"})

    body = check.json()
    assert (body["dailyLimit"], body["dailyLeft"], body["memo"], body["active"]) == (
        "50",
        "48",
        False,
        True,
    )
    assert (body["address"]["valid"], body["address"]["ready"]) == (True, True)
    assert bad_address.json()["address"]["valid"] is False
    assert over_limit.status_code == 409 and over_limit.json()["detail"]["code"] == "DAILY_LIMIT"
    assert over_spendable.json()["detail"]["code"] == "INSUFFICIENT_FUNDS"
    assert memo_on_arc.status_code == 422
    assert memo_on_arc.json()["detail"]["code"] == "MEMO_NOT_SUPPORTED"
    assert [i["amount"] for i in transactions.json()["items"]] == ["2"]


async def test_the_wallet_list_is_typed(
    client: tuple[httpx.AsyncClient, User], factory: Factory
) -> None:
    http, user = client
    await funded_wallet(factory, user)
    listed = await http.get("/api/wallets")
    wallet = listed.json()["platform"][0]
    assert set(wallet) >= {
        "id",
        "chain",
        "address",
        "activationStatus",
        "balances",
        "spendable",
        "gas",
    }
    assert listed.json()["connected"] == []


async def test_refresh_finds_a_topup_with_the_caller_on_the_same_session(
    factory: Factory, db: AsyncSession
) -> None:
    """Refresh sweeps and matches deposits to the wallet; the caller's row shares the
    request's session, as in the app, and must survive the rollback before the sweep."""
    job = await make_job(db)
    user = await buyer(factory, job)
    wallet = await funded_wallet(factory, user, usdc=0)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    async def caller(s: AsyncSession = Depends(get_session)) -> User:
        fresh = await s.get(User, user.id)
        assert fresh is not None
        return fresh

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = caller
    async with factory() as db2:
        await state.record_transfer(
            db2,
            chain=Chain.ARC,
            from_address=SENDER,
            to_address=wallet.custody_wallet.address,
            to_ref="",
            token="USDC",
            amount=4_000_000,
            external=True,
        )
        await db2.commit()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as http:
        refreshed = await http.post(f"/api/wallets/platform/{wallet.id}/refresh")
        history = await http.get(f"/api/wallets/platform/{wallet.id}/transactions")

    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["balances"]["USDC"] == "4"
    assert [(i["type"], i["amount"]) for i in history.json()["items"]] == [("deposit", "4")]
