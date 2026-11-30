"""Phase 11 without a network: the Stellar provider and indexer on an in-memory
Horizon, the Circle webhook signature and notification handling, the Circle sweep,
and the payment request data for connected wallets.

The real-network checks (LOCAL quickstart Stellar) are in
`tests_integration/test_stellar_local.py`.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from stellar_sdk import Keypair, MuxedAccount

from app.api.deps import get_session
from app.api.routes import webhooks as route
from app.indexers import circle as circle_indexer
from app.indexers import stellar as stellar_indexer
from app.indexers.base import DepositWriter
from app.main import app
from app.models.deposits import (
    ChainDeposit,
    CircleDepositDetail,
    DepositConfirmation,
    IndexerCursor,
    StellarDepositDetail,
)
from app.models.payments import (
    CircleCustodyWallet,
    CustodyWallet,
    StellarTransaction,
    StellarTxStatus,
)
from app.models.transfers import TransferKind, TransferStatus
from app.payments.chains.stellar.config import TESTNET_PASSPHRASE, TESTNET_USDC_ISSUER
from app.payments.core.config import Endpoints
from app.payments.core.enums import Chain, NetworkMode, ReadinessStatus, TransferState
from app.payments.core.money import Money
from app.payments.core.requests import build_payment_request
from app.payments.core.types import DepositTarget
from app.payments.custody.service import bootstrap_escrow
from app.payments.keys.local import LocalKeyManager
from app.payments.providers.circle import webhook
from app.payments.providers.circle.client import CircleClient
from app.payments.providers.stellar.horizon import HorizonClient
from app.payments.providers.stellar.provider import StellarError, build_gateway
from app.payments.registry import chain_config
from app.payments.transfer_engine import create_transfer
from tests.test_payments.stellar_fake import BASE, FakeHorizon

Factory = async_sessionmaker[AsyncSession]
USDC = f"USDC:{TESTNET_USDC_ISSUER}"


# ── Payment requests ──────────────────────────────────────────────────────────


def test_payment_requests_carry_what_a_connected_wallet_needs() -> None:
    stellar = chain_config(Chain.STELLAR, NetworkMode.TESTNET)
    account = Keypair.random().public_key
    request = build_payment_request(
        stellar,
        DepositTarget(Chain.STELLAR, account, "42", uuid.uuid4()),
        Money(25_000_000, stellar.usdc),
    )
    assert "memo=42" in request.uri and "memo_type=MEMO_ID" in request.uri
    assert request.extra["muxed_address"] == MuxedAccount(account, 42).account_muxed

    arc = chain_config(Chain.ARC, NetworkMode.TESTNET)
    payee = "0x52908400098527886E0F7030069857D2E4169EE7"
    evm = build_payment_request(
        arc, DepositTarget(Chain.ARC, payee, "", uuid.uuid4()), Money(1_500_000, arc.usdc)
    )
    assert evm.extra["to"] == arc.usdc.address
    assert evm.extra["data"] == (
        "0xa9059cbb" + payee[2:].lower().rjust(64, "0") + format(1_500_000, "x").rjust(64, "0")
    )


# ── Stellar provider on a fake Horizon ────────────────────────────────────────


@pytest.fixture
def horizon() -> FakeHorizon:
    return FakeHorizon(TESTNET_PASSPHRASE)


@pytest.fixture
def stellar(horizon: FakeHorizon) -> Any:
    config = dataclasses.replace(
        chain_config(Chain.STELLAR, NetworkMode.TESTNET),
        endpoints=Endpoints(horizon_url=BASE, friendbot_url=f"{BASE}/friendbot"),
    )
    client = HorizonClient(BASE, friendbot_url=f"{BASE}/friendbot", client_factory=horizon.client)
    return build_gateway(config, LocalKeyManager(), client)


def usdc(amount: str) -> Decimal:
    return Decimal(amount)


async def test_accounts_we_open_are_funded_and_trust_usdc(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    escrow = await stellar.wallets.create_wallet(db, label="STELLAR escrow")
    assert USDC in horizon.accounts[escrow.address].lines, "signed through the KeyManager"
    symbols = {m.token.symbol.value for m in await stellar.wallets.get_balances(db, escrow.address)}
    assert symbols == {"XLM", "USDC"}

    user = await stellar.wallets.create_wallet(db, label="user", open_accounts=False)
    token = stellar.config.usdc
    checks = [await stellar.addresses.check_can_receive(db, user.address, token)]
    horizon.fund(user.address, "1.5")
    checks.append(await stellar.addresses.check_can_receive(db, user.address, token))
    ref = await stellar.transfers.open_trustline(db, user, token, "trustline:1")
    assert (await stellar.transfers.get(db, ref)).state == TransferState.CONFIRMED
    checks.append(await stellar.addresses.check_can_receive(db, user.address, token))

    assert [c.status for c in checks] == [
        ReadinessStatus.NOT_READY,
        ReadinessStatus.NOT_READY,
        ReadinessStatus.READY,
    ]
    assert "doesn't exist" in checks[0].detail and "trustline" in checks[1].detail


async def payee(horizon: FakeHorizon, *, trusts: bool = True) -> str:
    address = Keypair.random().public_key
    horizon.fund(address)
    if trusts:
        horizon.accounts[address].lines[USDC] = Decimal(0)
    return address


async def test_a_fee_bumped_payment_is_sent_once(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    escrow = await stellar.wallets.create_wallet(db, label="escrow")
    gas = await stellar.wallets.create_wallet(db, label="STELLAR platform GAS")
    horizon.accounts[escrow.address].lines[USDC] = usdc("10")
    to = await payee(horizon)
    escrow_xlm, gas_xlm = horizon.accounts[escrow.address].xlm, horizon.accounts[gas.address].xlm

    money = Money(25_000_000, stellar.config.usdc)
    ref = await stellar.transfers.send(db, escrow, to, "", money, "release:1#0", fee_payer=gas)
    status = await stellar.transfers.get(db, ref)
    again = await stellar.transfers.send(db, escrow, to, "", money, "release:1#0", fee_payer=gas)

    assert status.state == TransferState.CONFIRMED and status.fee is not None
    assert status.fee.token.symbol.value == "XLM"
    assert again == ref and len(horizon.submissions) == 3, "two trustlines, then one payment"
    assert horizon.balance(to, USDC) == usdc("2.5")
    assert horizon.accounts[escrow.address].xlm == escrow_xlm, "the escrow pays no fee"
    assert horizon.accounts[gas.address].xlm < gas_xlm
    row = await db.scalar(select(StellarTransaction))
    assert row is not None and (row.fee_source_address, row.status) == (
        gas.address,
        StellarTxStatus.APPLIED,
    )


async def test_a_payment_carries_a_memo_id_or_a_text_memo(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    """FE-31: digits go as a memo id (escrow muxed ids, exchange ids), text as a text memo."""
    source = await stellar.wallets.create_wallet(db, label="user")
    horizon.accounts[source.address].lines[USDC] = usdc("10")
    to = await payee(horizon)
    money = Money(10_000_000, stellar.config.usdc)

    by_id = await stellar.transfers.send(db, source, to, "4242", money, "withdrawal:a")
    by_text = await stellar.transfers.send(db, source, to, "acct 7 ref", money, "withdrawal:b")

    memos = {horizon.transactions[r.tx_hash]["memo"] for r in (by_id, by_text)}
    assert memos == {4242, "acct 7 ref"}


async def test_a_crash_after_horizon_accepted_never_pays_twice(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    escrow = await stellar.wallets.create_wallet(db, label="escrow")
    horizon.accounts[escrow.address].lines[USDC] = usdc("10")
    to = await payee(horizon)
    money = Money(10_000_000, stellar.config.usdc)

    horizon.apply_then_timeout = True
    with pytest.raises(StellarError):
        await stellar.transfers.send(db, escrow, to, "", money, "refund:1#0")
    ref = await stellar.transfers.send(db, escrow, to, "", money, "refund:1#0")

    assert (await stellar.transfers.get(db, ref)).state == TransferState.CONFIRMED
    assert horizon.balance(to, USDC) == usdc("1"), "found by its hash, not sent again"


async def test_an_envelope_that_can_never_apply_is_replaced(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    escrow = await stellar.wallets.create_wallet(db, label="escrow")
    horizon.accounts[escrow.address].lines[USDC] = usdc("10")
    to = await payee(horizon)
    money = Money(10_000_000, stellar.config.usdc)

    horizon.fail_next = "tx_bad_seq"
    with pytest.raises(StellarError, match="tx_bad_seq"):
        await stellar.transfers.send(db, escrow, to, "", money, "payout:1#0")
    dead = await db.scalar(select(StellarTransaction))
    assert dead is not None and dead.status == StellarTxStatus.DEAD
    ref = await stellar.transfers.send(db, escrow, to, "", money, "payout:1#0")

    row = await db.get(StellarTransaction, uuid.UUID(ref.id), populate_existing=True)
    assert row is not None and (row.attempt, row.status) == (2, StellarTxStatus.APPLIED)
    assert horizon.balance(to, USDC) == usdc("1")


async def test_a_payment_without_a_trustline_fails_in_the_ledger(
    db: AsyncSession, horizon: FakeHorizon, stellar: Any
) -> None:
    escrow = await stellar.wallets.create_wallet(db, label="escrow")
    horizon.accounts[escrow.address].lines[USDC] = usdc("10")
    to = await payee(horizon, trusts=False)

    ref = await stellar.transfers.send(
        db, escrow, to, "", Money(10_000_000, stellar.config.usdc), "payout:2#0"
    )
    status = await stellar.transfers.get(db, ref)

    assert status.state == TransferState.FAILED and "op_no_trust" in (status.error or "")


# ── Stellar indexer ───────────────────────────────────────────────────────────


def test_the_invoice_reference_comes_from_the_muxed_id_or_the_memo() -> None:
    def ref(memo: Any = None, memo_type: str | None = None, muxed: str | None = None) -> Any:
        record = {"to_muxed_id": muxed, "transaction": {"memo": memo, "memo_type": memo_type}}
        return stellar_indexer.deposit_ref(record)

    assert [
        ref(muxed="7"),
        ref("7", "id"),
        ref("0007", "text"),
        ref("invoice 7", "text"),
        ref(),
    ] == ["7", "7", "7", None, None]
    assert stellar_indexer.operation_index(str((5 << 32) | (3 << 12) | 2)) == 2


async def test_the_indexer_stores_muxed_and_memo_payments_once(
    factory: Factory, horizon: FakeHorizon, monkeypatch: pytest.MonkeyPatch
) -> None:
    escrow = Keypair.random().public_key

    async def watched(db: AsyncSession, chain: Chain) -> set[str]:
        return {escrow}

    monkeypatch.setattr(stellar_indexer, "watched_addresses", watched)
    usdc_fields = {"asset_type": "credit_alphanum4", "asset_code": "USDC"}
    common = {"to": escrow, "from": Keypair.random().public_key, "amount": "2.5000000"}
    horizon.add_payment(
        {
            **common,
            **usdc_fields,
            "asset_issuer": TESTNET_USDC_ISSUER,
            "to_muxed": MuxedAccount(escrow, 7).account_muxed,
            "to_muxed_id": "7",
            "transaction": {"memo_type": "none", "ledger": 10},
        }
    )
    horizon.add_payment(
        {
            **common,
            **usdc_fields,
            "asset_issuer": TESTNET_USDC_ISSUER,
            "transaction": {"memo": "7", "memo_type": "id", "ledger": 11},
        }
    )
    horizon.add_payment(
        {**common, **usdc_fields, "asset_issuer": Keypair.random().public_key}
    )  # someone else's "USDC"
    client = HorizonClient(BASE, client_factory=horizon.client)
    indexer = stellar_indexer.StellarIndexer(factory, horizon=client)
    writer = DepositWriter(factory)

    first = await indexer.poll(writer)
    second = await indexer.sweep(writer)

    async with factory() as db:
        deposits = list(await db.scalars(select(ChainDeposit)))
        details = list(await db.scalars(select(StellarDepositDetail)))
    assert (first, second) == (2, 0)
    assert {(d.to_ref, int(d.amount_base), d.confirmation) for d in deposits} == {
        ("7", 25_000_000, DepositConfirmation.FINAL)
    }
    assert len(deposits) == 2 and {d.muxed_id for d in details} == {"7", None}
    assert {d.memo for d in details} == {None, "7"}


# ── Circle webhook ────────────────────────────────────────────────────────────


@pytest.fixture
def circle_key() -> tuple[ec.EllipticCurvePrivateKey, str]:
    webhook.forget_keys()
    private = ec.generate_private_key(ec.SECP256R1())
    der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, base64.b64encode(der).decode()


def sign(private: ec.EllipticCurvePrivateKey, body: bytes) -> str:
    return base64.b64encode(private.sign(body, ec.ECDSA(hashes.SHA256()))).decode()


async def test_circle_webhooks_are_verified_with_circles_key(
    circle_key: tuple[ec.EllipticCurvePrivateKey, str],
) -> None:
    private, public = circle_key
    fetched: list[str] = []

    async def fetch(key_id: str) -> str:
        fetched.append(key_id)
        return public

    body = json.dumps({"notificationType": "webhooks.test"}).encode()
    await webhook.verify_signature(body, sign(private, body), "key-1", fetch=fetch)
    await webhook.verify_signature(body, sign(private, body), "key-1", fetch=fetch)
    assert fetched == ["key-1"], "a key never changes for its id: cached"

    other = ec.generate_private_key(ec.SECP256R1())
    for bad_body, signature, key_id in (
        (body + b" ", sign(private, body), "key-1"),  # the body was changed
        (body, sign(other, body), "key-1"),  # someone else's key
        (body, None, "key-1"),
        (body, sign(private, body), None),
        (body, "not base64!", "key-1"),
    ):
        with pytest.raises(webhook.CircleWebhookSignatureError):
            await webhook.verify_signature(bad_body, signature, key_id, fetch=fetch)


async def test_the_webhook_route_rejects_a_bad_signature(
    db: AsyncSession,
    circle_key: tuple[ec.EllipticCurvePrivateKey, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private, public = circle_key
    seen: list[dict[str, Any]] = []

    async def fetch(self: Any, key_id: str) -> str:
        return public

    async def handle(session: AsyncSession, payload: dict[str, Any]) -> str:
        seen.append(payload)
        return "stored"

    monkeypatch.setattr(CircleClient, "notification_public_key", fetch)
    monkeypatch.setattr(route, "handle_notification", handle)

    async def session():  # type: ignore[no-untyped-def]
        yield db

    app.dependency_overrides[get_session] = session
    body = json.dumps({"notificationType": "transactions.inbound", "notification": {}}).encode()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            bad = await http.post(
                "/webhooks/circle",
                content=body,
                headers={"X-Circle-Signature": sign(private, b"{}"), "X-Circle-Key-Id": "k"},
            )
            good = await http.post(
                "/webhooks/circle",
                content=body,
                headers={"X-Circle-Signature": sign(private, body), "X-Circle-Key-Id": "k"},
            )
            old = await http.post("/api/webhooks/circle", content=body)
    finally:
        app.dependency_overrides.clear()

    assert (bad.status_code, good.status_code, old.status_code) == (401, 200, 404)
    assert len(seen) == 1


# ── Circle notifications and the sweep ────────────────────────────────────────


class FakeCircle:
    """Token lookup and list-transactions, as the Circle client returns them."""

    def __init__(self, usdc_address: str) -> None:
        self.usdc_address = usdc_address
        self.inbound: list[dict[str, Any]] = []

    async def token(self, token_id: str) -> dict[str, Any]:
        address = self.usdc_address if token_id == "usdc" else "0xdead"
        return {"id": token_id, "symbol": "USDC", "tokenAddress": address}

    async def list_inbound(
        self, *, wallet_ids: list[str], since: datetime | None, page_after: str | None = None
    ) -> list[dict[str, Any]]:
        return [t for t in self.inbound if t["walletId"] in wallet_ids]


def circle_tx(to: str, state: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": extra.pop("id", "c-tx-1"),
        "blockchain": "ARC-TESTNET",
        "walletId": "w-1",
        "tokenId": "usdc",
        "amounts": ["2.5"],
        "destinationAddress": to,
        "sourceAddress": "0x" + "11" * 20,
        "state": state,
        "txHash": "0x" + "ab" * 32,
        "transactionType": "INBOUND",
        "createDate": "2026-11-25T10:00:00Z",
        **extra,
    }


@pytest.fixture
async def arc_escrow(factory: Factory, monkeypatch: pytest.MonkeyPatch) -> tuple[str, FakeCircle]:
    """A watched Arc escrow address, Arc treated as a Circle chain."""
    async with factory() as db:
        (escrow,) = await bootstrap_escrow(db, Chain.ARC, 1)
        await db.refresh(escrow, ["custody_wallet"])
        address = escrow.custody_wallet.address
        db.add(
            CircleCustodyWallet(
                custody_wallet_id=escrow.custody_wallet_id,
                circle_wallet_id="w-1",
                circle_wallet_set_id="set-1",
            )
        )
        await db.commit()
    testnet_arc = chain_config(Chain.ARC, NetworkMode.TESTNET)
    monkeypatch.setattr(circle_indexer, "chain_of", lambda blockchain: Chain.ARC)
    monkeypatch.setattr(circle_indexer, "chain_config", lambda chain: testnet_arc)
    return address, FakeCircle(testnet_arc.usdc.address or "")


async def test_inbound_notifications_become_one_deposit(
    factory: Factory, arc_escrow: tuple[str, FakeCircle]
) -> None:
    address, fake = arc_escrow
    outcomes = []
    for state in ("CONFIRMED", "COMPLETE", "CONFIRMED"):  # out of order, and repeated
        async with factory() as db:
            outcomes.append(
                await circle_indexer.handle_notification(
                    db,
                    {
                        "notificationType": "transactions.inbound",
                        "notification": circle_tx(address, state),
                    },
                    fake,  # type: ignore[arg-type]
                )
            )
            await db.commit()
    async with factory() as db:
        other_token = await circle_indexer.handle_notification(
            db,
            {
                "notificationType": "transactions.inbound",
                "notification": circle_tx(address, "COMPLETE", id="c-tx-2", tokenId="eurc"),
            },
            fake,  # type: ignore[arg-type]
        )
        stranger = await circle_indexer.handle_notification(
            db,
            {
                "notificationType": "transactions.inbound",
                "notification": circle_tx("0x" + "99" * 20, "COMPLETE", id="c-tx-3"),
            },
            fake,  # type: ignore[arg-type]
        )
        (deposit,) = list(await db.scalars(select(ChainDeposit)))
        detail = await db.get(CircleDepositDetail, deposit.id)

    assert outcomes == ["stored", "stored", "known"]
    assert (other_token, stranger) == ("not a USDC deposit we record", "not a watched wallet")
    assert (deposit.confirmation, int(deposit.amount_base)) == (
        DepositConfirmation.FINAL,
        2_500_000,
    )
    assert detail is not None and detail.state == "COMPLETE"


async def test_the_sweep_catches_what_the_webhook_missed(
    factory: Factory, arc_escrow: tuple[str, FakeCircle], monkeypatch: pytest.MonkeyPatch
) -> None:
    address, fake = arc_escrow
    fake.inbound = [
        circle_tx(address, "COMPLETE", id="c-1"),
        circle_tx(address, "COMPLETE", id="c-2", txHash="0x" + "cd" * 32),
        circle_tx(address, "QUEUED", id="c-3", txHash="0x" + "ef" * 32),
    ]
    monkeypatch.setattr(circle_indexer.CircleIndexer, "__init__", _indexer_init(fake))
    indexer = circle_indexer.CircleIndexer(Chain.ARC, factory)
    writer = DepositWriter(factory)

    first = await indexer.sweep(writer)
    second = await indexer.sweep(writer)

    assert (first, second) == (2, 0)
    async with factory() as db:
        cursor = await db.scalar(select(IndexerCursor.cursor))
    assert cursor is not None and datetime.fromisoformat(cursor) == datetime(
        2026, 11, 25, 10, 0, tzinfo=UTC
    )


def _indexer_init(fake: FakeCircle) -> Any:
    def init(self: Any, chain: Chain, factory: Factory, client: Any = None) -> None:
        circle_indexer.ChainIndexer.__init__(self, factory)
        self.chain = chain
        self.name = "circle-arc"
        self.config = chain_config(Chain.ARC, NetworkMode.TESTNET)
        self.client = fake
        self.sweep_interval = 60.0
        self.stream_key = "set-1:ARC"

    return init


async def test_an_outbound_notification_refreshes_its_transfer(
    factory: Factory, arc_escrow: tuple[str, FakeCircle], monkeypatch: pytest.MonkeyPatch
) -> None:
    address, _ = arc_escrow
    refreshed: list[str | None] = []

    async def refresh(db: AsyncSession, transfer: Any) -> None:
        refreshed.append(transfer.provider_ref)

    monkeypatch.setattr(circle_indexer, "refresh_from_provider", refresh)
    async with factory() as db:
        source = await db.scalar(select(CustodyWallet).where(CustodyWallet.address == address))
        assert source is not None
        transfer = await create_transfer(
            db,
            kind=TransferKind.TRUSTLINE,
            source=source,
            token="USDC",
            to_address=address,
            to_ref=None,
            amount_base=0,
            idempotency_key="outbound-test",
            ledger_type=None,
        )
        transfer.provider_ref, transfer.status = "c-out-1", TransferStatus.SUBMITTED
        await db.commit()

    outcomes = []
    for circle_id in ("c-out-1", "nope"):
        async with factory() as db:
            outcomes.append(
                await circle_indexer.handle_notification(
                    db,
                    {
                        "notificationType": "transactions.outbound",
                        "notification": {"id": circle_id, "blockchain": "ARC-TESTNET"},
                    },
                )
            )
    assert outcomes == ["transfer refreshed", "unknown transfer"]
    assert refreshed == ["c-out-1"]
