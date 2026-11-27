"""Phase 11a acceptance on a real (private) Stellar network: the quickstart container.

Runs only with STELLAR_LOCAL_HORIZON=true and Horizon reachable (see `make
test-integration-stellar`); otherwise every test here is skipped.

- A muxed (`M…`) payment and a `G…` + memo-id payment pay the same invoice.
- Acceptance sends the agent's payout as a fee-bumped transaction (the GAS account
  pays the fee), the platform fee to FEES, and the chain reconciles.
- A user platform wallet is opened by the user's XLM, gets its USDC trustline from
  a TRUSTLINE transfer signed by our key, and becomes ACTIVE.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select
from stellar_sdk import Account, Asset, Keypair, MuxedAccount, TransactionBuilder

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.stellar import StellarIndexer
from app.models.agents import Agent, AgentAction, AgentStatus
from app.models.deposits import ChainDeposit, StellarDepositDetail
from app.models.invoices import Invoice, InvoiceItemKind, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.payments import (
    AgentPayoutAddress,
    CustodyWallet,
    PlatformWallet,
    PlatformWalletPurpose,
    StellarTransaction,
)
from app.models.sessions import Session, SessionPhase
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.user_wallets import ActivationStatus, UserPlatformWallet
from app.models.users import User, UserRole, UserStatus
from app.outbox.dispatcher import dispatch_pending
from app.payments import platform_wallets, registry
from app.payments.balances import find_drift, sync_all
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.invoices import InvoiceService, ItemRequest
from app.payments.network_fees import invalidate, set_network_fee
from app.payments.providers.stellar import local
from app.payments.providers.stellar.horizon import HorizonClient
from app.payments.transfer_engine import run_settlement
from app.sessions.jobs import JobService
from tests_integration.test_chain_core import wipe_payments

N = 100_000  # 0.01 USDC (7 decimals on Stellar)


def _horizon_up() -> bool:
    if not settings.STELLAR_LOCAL_HORIZON:
        return False
    try:
        return httpx.get(
            registry.chain_config(Chain.STELLAR).endpoints.horizon_url, timeout=3
        ).is_success
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(
    not _horizon_up(), reason="needs STELLAR_LOCAL_HORIZON=true and the quickstart container"
)


def horizon() -> HorizonClient:
    config = registry.chain_config(Chain.STELLAR)
    return HorizonClient(config.endpoints.horizon_url, friendbot_url=config.endpoints.friendbot_url)


async def outside_account(usdc: Asset | None = None) -> Keypair:
    """A funded account we don't hold (a payer, an agent's payout address)."""
    keypair = Keypair.random()
    client = horizon()
    await client.fund(keypair.public_key)
    if usdc is not None:
        await submit(keypair, lambda b: b.append_change_trust_op(usdc))
    return keypair


async def submit(keypair: Keypair, add_ops: Any, *, memo_id: int | None = None) -> str:
    client = horizon()
    account = await client.account(keypair.public_key)
    assert account is not None
    builder = TransactionBuilder(
        Account(keypair.public_key, int(account["sequence"])),
        network_passphrase=registry.chain_config(Chain.STELLAR).network_id,
        base_fee=100,
    )
    add_ops(builder)
    if memo_id is not None:
        builder.add_id_memo(memo_id)
    envelope = builder.set_timeout(60).build()
    envelope.sign(keypair)
    return str((await client.submit(envelope.to_xdr()))["hash"])


async def balance(address: str, asset: Asset) -> Decimal:
    account = await horizon().account(address)
    assert account is not None
    for line in account["balances"]:
        if line.get("asset_code") == asset.code and line.get("asset_issuer") == asset.issuer:
            return Decimal(line["balance"])
    return Decimal(0)


async def trusts(address: str, asset: Asset) -> bool:
    account = await horizon().account(address)
    assert account is not None
    return any(
        line.get("asset_code") == asset.code and line.get("asset_issuer") == asset.issuer
        for line in account["balances"]
    )


@pytest.fixture
async def network(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, Any]]:
    """The issuer, FEES, GAS and the shared escrow account on a clean database."""
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        key = await local.issuer_key(db)
        await db.commit()
    issuer = stellar_address(bytes.fromhex(key.public_key))
    monkeypatch.setattr(settings, "STELLAR_USDC_ISSUER", issuer)
    registry.get_gateway.cache_clear()
    async with AsyncSessionLocal() as db:
        result = await local.bootstrap_local(db)
        await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="integration")
        await set_network_fee(
            db, chain=Chain.STELLAR, token="USDC", amount_base=N, by=None, reason="t"
        )
        await db.commit()
    await invalidate(Chain.STELLAR, "USDC")
    assert result.issuer_configured and result.issuer == issuer
    yield {"usdc": Asset("USDC", issuer), "issuer": issuer}
    await wipe_payments()
    registry.get_gateway.cache_clear()


@pytest.fixture
async def job(network: dict[str, Any]) -> AsyncIterator[tuple[Job, Keypair]]:
    """A Stellar-payable agent (its payout account trusts USDC) and a job."""
    payout = await outside_account(network["usdc"])
    async with AsyncSessionLocal() as db:
        buyer = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        owner = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        db.add_all([buyer, owner])
        await db.flush()
        agent = Agent(
            owner_id=owner.id,
            name="Payee",
            slug=f"payee-{uuid.uuid4().hex[:8]}",
            description="d",
            base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
            status=AgentStatus.ACTIVE,
            categories=[],
            tags=[],
            pricing_summary={},
        )
        db.add(agent)
        await db.flush()
        db.add_all(
            [
                AgentAction(
                    agent_id=agent.id,
                    name="summarize",
                    description="d",
                    pricing={"model": "FIXED", "amount": "10", "token": "USDC"},
                    accepted_payment=[{"chain": "STELLAR", "token": "USDC"}],
                ),
                AgentPayoutAddress(
                    agent_id=agent.id,
                    chain=Chain.STELLAR,
                    token="USDC",
                    address=payout.public_key,
                    readiness_status=ReadinessStatus.READY,
                ),
            ]
        )
        session = Session(
            user_id=buyer.id, agent_id=agent.id, phase=SessionPhase.IN_JOB, payment_chain="STELLAR"
        )
        db.add(session)
        await db.flush()
        row = Job(
            session_id=session.id,
            seq=1,
            buyer_id=buyer.id,
            agent_id=agent.id,
            action="summarize",
            arguments={},
            status=JobStatus.CREATED,
        )
        db.add(row)
        await db.commit()
    yield row, payout
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Session).where(Session.id == session.id))
        await db.execute(delete(Agent).where(Agent.id == agent.id))
        await db.execute(delete(User).where(User.id.in_([buyer.id, owner.id])))
        await db.commit()


async def drain(rounds: int = 6) -> None:
    indexer = StellarIndexer(AsyncSessionLocal, horizon=horizon())
    for _ in range(rounds):
        await run_settlement()
        await indexer.poll(DepositWriter(AsyncSessionLocal))
        await dispatch_pending()


async def test_muxed_and_memo_payments_pay_one_invoice_and_release_on_acceptance(
    network: dict[str, Any], job: tuple[Job, Keypair]
) -> None:
    row, payout = job
    usdc = network["usdc"]
    async with AsyncSessionLocal() as db:
        found = await db.get(Job, row.id)
        assert found is not None
        created = await InvoiceService(db).create(
            found,
            chain=Chain.STELLAR,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, "10", "USDC")],
            action="summarize",
            description=None,
        )
        found.status = JobStatus.AWAITING_PAYMENT
        await db.commit()
    target, muxed_id = created.target.address, int(created.target.to_ref)
    assert created.request.extra["muxed_address"] == MuxedAccount(target, muxed_id).account_muxed

    payer = await outside_account(usdc)
    async with AsyncSessionLocal() as db:
        await local.mint(db, payer.public_key, "20")
    await submit(
        payer,
        lambda b: b.append_payment_op(MuxedAccount(target, muxed_id).account_muxed, usdc, "4"),
    )
    await submit(payer, lambda b: b.append_payment_op(target, usdc, "6"), memo_id=muxed_id)
    await drain()

    async with AsyncSessionLocal() as db:
        invoice = await db.get(Invoice, created.invoice.id)
        details = list(await db.scalars(select(StellarDepositDetail)))
        deposits = list(await db.scalars(select(ChainDeposit)))
    assert invoice is not None and invoice.status == InvoiceStatus.PAID
    assert int(invoice.received_base) == 100_000_000
    assert {(d.muxed_id, d.memo) for d in details} == {
        (None, str(muxed_id)),
        (str(muxed_id), None),
    }
    assert {d.to_ref for d in deposits} == {str(muxed_id)}

    async with AsyncSessionLocal() as db:
        await JobService(db).deliver(row.id, {"message": "done"})
        await JobService(db).accept(row.id)
        await db.commit()
    await drain()

    async with AsyncSessionLocal() as db:
        release = await db.scalar(
            select(Transfer).where(Transfer.kind == TransferKind.ESCROW_RELEASE)
        )
        gas = await db.scalar(
            select(CustodyWallet)
            .join(PlatformWallet, PlatformWallet.custody_wallet_id == CustodyWallet.id)
            .where(
                PlatformWallet.chain == Chain.STELLAR,
                PlatformWallet.purpose == PlatformWalletPurpose.GAS,
            )
        )
        envelope = await db.scalar(
            select(StellarTransaction).where(StellarTransaction.tx_hash == release.tx_hash)  # type: ignore[union-attr]
        )
        paid = await db.get(Invoice, created.invoice.id)
    assert release is not None and release.status == TransferStatus.CONFIRMED
    assert gas is not None and envelope is not None
    assert envelope.fee_source_address == gas.address, "fee-bumped by the GAS account"
    assert paid is not None and paid.status == InvoiceStatus.DISBURSED
    assert await balance(payout.public_key, usdc) == Decimal("9.49")
    await sync_all()
    async with AsyncSessionLocal() as db:
        assert await find_drift(db) == []


async def test_a_user_wallet_is_activated_by_its_owners_xlm(network: dict[str, Any]) -> None:
    async with AsyncSessionLocal() as db:
        user = User(
            email=f"{uuid.uuid4().hex[:8]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
        )
        db.add(user)
        await db.flush()
        wallet = await platform_wallets.create(db, user, Chain.STELLAR)
        await db.commit()
        address = wallet.custody_wallet.address
    assert wallet.activation_status == ActivationStatus.AWAITING_FUNDING

    funder = await outside_account()
    await submit(funder, lambda b: b.append_create_account_op(address, "3"))
    for _ in range(4):
        await drain(rounds=1)
        async with AsyncSessionLocal() as db:
            row = await db.get(UserPlatformWallet, wallet.id, populate_existing=True)
            assert row is not None
            await db.refresh(row, ["custody_wallet"])
            await platform_wallets.refresh_activation(db, row)
            await db.commit()
            status = row.activation_status
        if status == ActivationStatus.ACTIVE:
            break

    assert status == ActivationStatus.ACTIVE
    assert await trusts(address, network["usdc"])
    async with AsyncSessionLocal() as db:
        trustline = await db.scalar(select(Transfer).where(Transfer.kind == TransferKind.TRUSTLINE))
        await db.execute(delete(UserPlatformWallet).where(UserPlatformWallet.id == wallet.id))
        await db.execute(delete(User).where(User.id == user.id))
        await db.commit()
    assert trustline is not None and trustline.status == TransferStatus.CONFIRMED
