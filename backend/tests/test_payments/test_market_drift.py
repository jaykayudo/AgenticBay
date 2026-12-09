"""The network-fee drift on chains whose gas isn't USDC, valued in USD (Phase 20, task 4,
GAP-PAY-16). Prices come from the oracle's cache; without them the chain is skipped."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.platform_settings import FEES_NETWORK_FEE_DRIFT_RATIO, platform_settings
from app.market_data import cache as market_cache
from app.market_data.base import UsdQuote
from app.models.ledger import LedgerAccountKind, LedgerTxType
from app.models.outbox import OutboxEvent
from app.models.payments import CustodyWallet, PlatformWalletPurpose
from app.payments import alerts
from app.payments.accounts import NETWORK_FEE_SUB_REF
from app.payments.core.enums import Chain
from app.payments.custody.service import bootstrap_platform
from app.payments.ledger import LedgerService, Posting, account

SOL_GAS = 10_000_000  # 0.01 SOL = $0.60 at $60


async def _solana_books(db: AsyncSession, *, collected_usdc_base: int) -> None:
    """30 days of Solana: gas paid in SOL by GAS, network fees collected in USDC by FEES."""
    wallets = {w.purpose: w for w in await bootstrap_platform(db, Chain.SOLANA)}
    gas = await db.get(CustodyWallet, wallets[PlatformWalletPurpose.GAS].custody_wallet_id)
    fees = await db.get(CustodyWallet, wallets[PlatformWalletPurpose.FEES].custody_wallet_id)
    assert gas is not None and fees is not None
    payer = await account(
        db,
        chain=Chain.SOLANA,
        token="SOL",
        address=gas.address,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=gas.id,
    )
    network = await account(
        db, chain=Chain.SOLANA, token="SOL", address="network", kind=LedgerAccountKind.NETWORK
    )
    await LedgerService(db).post(
        LedgerTxType.GAS,
        chain=Chain.SOLANA,
        token="SOL",
        postings=[Posting(payer, -SOL_GAS), Posting(network, SOL_GAS)],
        idempotency_key="test:sol-gas",
    )
    collected = await account(
        db,
        chain=Chain.SOLANA,
        token="USDC",
        address=fees.address,
        kind=LedgerAccountKind.CUSTODIAL,
        sub_ref=NETWORK_FEE_SUB_REF,
        custody_wallet_id=fees.id,
    )
    buyer = await account(
        db, chain=Chain.SOLANA, token="USDC", address="buyer", kind=LedgerAccountKind.EXTERNAL
    )
    await LedgerService(db).post(
        LedgerTxType.INVOICE_PAYMENT,
        chain=Chain.SOLANA,
        token="USDC",
        postings=[Posting(collected, collected_usdc_base), Posting(buyer, -collected_usdc_base)],
        idempotency_key="test:sol-fees",
    )
    await platform_settings.set(db, FEES_NETWORK_FEE_DRIFT_RATIO, 1.0, reason="t")
    await db.commit()


async def _prices(**usd: str) -> None:
    now = datetime.now(UTC)
    await market_cache.write_quotes(
        {a: UsdQuote(a, Decimal(v), now, now, "fixed") for a, v in usd.items()}
    )


async def _drift_events(db: AsyncSession) -> list[dict]:
    rows = await db.scalars(select(OutboxEvent))
    return [e.payload["data"] for e in rows if e.payload.get("event") == "admin_network_fee_drift"]


@pytest.fixture(autouse=True)
def prices_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "fixed")


async def test_solana_fees_below_gas_in_usd_raise_the_alert(db: AsyncSession) -> None:
    await _solana_books(db, collected_usdc_base=300_000)  # $0.30 collected vs $0.60 of gas
    await _prices(SOL="60", USDC="1")

    sent = await alerts.network_fee_drift(db)
    await db.flush()

    assert sent == 1
    (data,) = await _drift_events(db)
    assert data["chain"] == "SOLANA" and data["ratio"] == "0.50"
    assert (data["collected_usd"], data["gas_spent_usd"]) == ("0.30", "0.60")
    assert data["attribution"] == "Data provided by CoinMarketCap.com"


async def test_solana_fees_covering_gas_raise_nothing(db: AsyncSession) -> None:
    await _solana_books(db, collected_usdc_base=1_200_000)  # $1.20 vs $0.60
    await _prices(SOL="60", USDC="1")

    assert await alerts.network_fee_drift(db) == 0


async def test_without_a_fresh_price_the_chain_is_skipped(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _solana_books(db, collected_usdc_base=1)  # would alert if priced
    await _prices(USDC="1")  # no SOL quote

    assert await alerts.network_fee_drift(db) == 0
    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "off")
    await _prices(SOL="60", USDC="1")
    assert await alerts.network_fee_drift(db) == 0, "off: no prices, so no USD drift"


async def _solana_row(db: AsyncSession) -> dict:
    (row,) = [r for r in await alerts.fee_report(db) if r["chain"] == "SOLANA"]
    return row


async def test_the_fee_report_shows_usd_next_to_each_amount(db: AsyncSession) -> None:
    await _solana_books(db, collected_usdc_base=300_000)
    await _prices(SOL="60", USDC="1")

    row = await _solana_row(db)

    assert row["last30Days"]["gasSpentUsd"] == {"SOL": "0.60"}
    assert row["last30Days"]["networkFeeUsd"] == "0.30"
    assert row["fees"]["availableUsd"]["network_fee"] == "0.30"
    assert row["gas"]["polledUsd"] == "0.00"
    assert row["prices"]["SOL"]["usd"] == "60"
    assert row["attribution"] == "Data provided by CoinMarketCap.com"


async def test_without_prices_the_usd_fields_are_null_not_zero(db: AsyncSession) -> None:
    await _solana_books(db, collected_usdc_base=300_000)

    row = await _solana_row(db)

    assert row["last30Days"]["gasSpentUsd"] == {"SOL": None}
    assert row["last30Days"]["networkFeeUsd"] is None
    assert row["prices"] == {"USDC": None, "SOL": None} and row["attribution"] is None


async def test_a_fee_is_suggested_from_gas_and_prices_but_never_set(db: AsyncSession) -> None:
    from app.market_data.suggestions import suggested_network_fees  # noqa: PLC0415
    from app.payments.network_fees import network_fee_base  # noqa: PLC0415

    await _solana_books(db, collected_usdc_base=1)
    before = await network_fee_base(db, Chain.SOLANA, "USDC")

    unpriced = (await suggested_network_fees(db))["SOLANA"]
    await _prices(SOL="60", USDC="1")
    priced = (await suggested_network_fees(db))["SOLANA"]

    assert (unpriced["amountBase"], unpriced["reason"]) == (None, "price unavailable")
    # 0.01 SOL × $60 = $0.60, + 20 % = 0.72 USDC
    assert priced["amountBase"] == "720000" and priced["gasToken"] == "SOL"
    assert await network_fee_base(db, Chain.SOLANA, "USDC") == before, "a suggestion only"


async def test_arc_suggestions_need_no_price(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.market_data.suggestions import suggested_network_fees  # noqa: PLC0415

    monkeypatch.setattr(settings, "MARKET_DATA_PROVIDER", "off")
    wallets = {w.purpose: w for w in await bootstrap_platform(db, Chain.ARC)}
    gas = await db.get(CustodyWallet, wallets[PlatformWalletPurpose.GAS].custody_wallet_id)
    assert gas is not None
    payer = await account(
        db,
        chain=Chain.ARC,
        token="USDC",
        address=gas.address,
        kind=LedgerAccountKind.CUSTODIAL,
        custody_wallet_id=gas.id,
    )
    network = await account(
        db, chain=Chain.ARC, token="USDC", address="network", kind=LedgerAccountKind.NETWORK
    )
    await LedgerService(db).post(
        LedgerTxType.GAS,
        chain=Chain.ARC,
        token="USDC",
        postings=[Posting(payer, -1000), Posting(network, 1000)],
        idempotency_key="test:arc-gas",
    )
    await db.commit()

    arc = (await suggested_network_fees(db))["ARC"]

    assert arc["amountBase"] == "1200" and arc["priceAsOf"] is None
