"""The simulated provider (D-59), escrow strategies (D-12, D-13), payout addresses (D-36,
C-2) and invoices on them, in LOCAL mode."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.core.platform_settings import SIM_FAILURE_RATE, platform_settings
from app.main import app
from app.models.agents import Agent, AgentStatus
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.payments import (
    AgentPayoutAddress,
    PayoutReadinessCheck,
    PlatformWalletPurpose,
    SimTransfer,
    SimulatedCustodyWallet,
)
from app.models.sessions import Session, SessionPhase
from app.models.users import User, UserRole, UserStatus
from app.models.wallets import EscrowWallet, EscrowWalletStatus
from app.payments.core.encoding import normalize_evm, normalize_solana, normalize_stellar
from app.payments.core.enums import Chain, ReadinessStatus, TransferState
from app.payments.core.escrow import release_cooldowns
from app.payments.core.money import Money
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform, custody_ref
from app.payments.keys.local import verify
from app.payments.keys.registry import get_key_manager
from app.payments.payout import (
    PayoutAddressError,
    active_addresses,
    add_address,
    address_history,
    check_readiness,
    payable_chains,
    remove_address,
    replace_address,
)
from app.payments.providers.simulated import state
from app.payments.registry import get_gateway
from app.services.invoice_service import InvoiceService

Factory = async_sessionmaker[AsyncSession]
ARC_PAYOUT = "0x52908400098527886E0F7030069857D2E4169EE7"


def usdc(chain: Chain, amount: int) -> Money:
    return Money(amount, get_gateway(chain).config.usdc)


# ── Bootstrap ─────────────────────────────────────────────────────────────────


async def test_bootstrap_creates_platform_and_escrow_wallets_on_every_chain(
    db: AsyncSession,
) -> None:
    formats = {
        Chain.ARC: normalize_evm,
        Chain.SOLANA: normalize_solana,
        Chain.STELLAR: normalize_stellar,
    }
    for chain in Chain:
        platform = await bootstrap_platform(db, chain)
        assert {w.purpose for w in platform} == set(PlatformWalletPurpose)
        again = await bootstrap_platform(db, chain)
        assert [w.id for w in again] == [w.id for w in platform], "idempotent"
        for wallet in platform:
            ref = await custody_ref(db, wallet.custody_wallet_id)
            assert formats[chain](ref.address) == ref.address

    pool = await bootstrap_escrow(db, Chain.ARC, 3)
    assert len(pool) == 3 and {e.status for e in pool} == {EscrowWalletStatus.AVAILABLE}
    shared = await bootstrap_escrow(db, Chain.STELLAR, 5)
    assert len(shared) == 1 and shared[0].next_muxed_id == 1
    assert [e.id for e in await bootstrap_escrow(db, Chain.STELLAR, 1)] == [shared[0].id]


# ── Escrow strategies ─────────────────────────────────────────────────────────


async def test_pooled_escrow_locks_cools_down_and_is_reused(db: AsyncSession) -> None:
    gateway = get_gateway(Chain.SOLANA)
    (only,) = await bootstrap_escrow(db, Chain.SOLANA, 1)
    first_invoice, second_invoice = uuid.uuid4(), uuid.uuid4()

    first = await gateway.escrow.allocate(db, first_invoice)
    second = await gateway.escrow.allocate(db, second_invoice)  # pool empty: grows

    assert first.escrow_wallet_id == only.id and first.to_ref == ""
    assert second.escrow_wallet_id != only.id
    await gateway.escrow.release(db, first)
    cooled = await db.get(EscrowWallet, only.id, populate_existing=True)
    assert cooled is not None and cooled.status == EscrowWalletStatus.COOLDOWN
    assert cooled.locked_invoice_id == first_invoice, "a late payment still maps"

    assert await release_cooldowns(db) == 0, "7 days of cooldown first"
    assert await release_cooldowns(db, now=datetime.now(UTC) + timedelta(days=8)) == 1
    back = await db.get(EscrowWallet, only.id, populate_existing=True)
    assert back is not None and back.status == EscrowWalletStatus.AVAILABLE
    assert back.locked_invoice_id is None


async def test_shared_account_hands_out_increasing_muxed_ids(db: AsyncSession) -> None:
    gateway = get_gateway(Chain.STELLAR)
    targets = [await gateway.escrow.allocate(db, uuid.uuid4()) for _ in range(3)]

    assert [t.to_ref for t in targets] == ["1", "2", "3"]
    assert len({t.address for t in targets}) == 1
    await gateway.escrow.release(db, targets[0])  # nothing to give back
    assert (await gateway.escrow.allocate(db, uuid.uuid4())).to_ref == "4"


# ── Transfers ─────────────────────────────────────────────────────────────────


async def test_signed_transfer_confirms_and_moves_balances(db: AsyncSession) -> None:
    gateway = get_gateway(Chain.ARC)
    (fees, _gas) = await bootstrap_platform(db, Chain.ARC)
    source = await custody_ref(db, fees.custody_wallet_id)
    await state.credit(db, Chain.ARC, source.address, "USDC", 2_000_000)

    ref = await gateway.transfers.send(db, source, ARC_PAYOUT, "", usdc(Chain.ARC, 1_500_000), "k1")
    again = await gateway.transfers.send(
        db, source, ARC_PAYOUT, "", usdc(Chain.ARC, 1_500_000), "k1"
    )

    assert again.id == ref.id, "idempotent"
    status = await gateway.transfers.get(db, ref)
    assert status.state == TransferState.CONFIRMED and status.tx_hash.startswith("0x")
    balances = {
        m.token.symbol.value: m.amount_base
        for m in await gateway.wallets.get_balances(db, ARC_PAYOUT)
    }
    assert balances.get("USDC") == 1_500_000
    left = await state.balance_row(db, Chain.ARC, source.address, "USDC")
    assert left is not None and int(left.balance_base) == 500_000

    transfer = await db.get(SimTransfer, uuid.UUID(ref.id))
    custody = await db.get(SimulatedCustodyWallet, source.id)
    assert transfer is not None and custody is not None and transfer.signature
    key = await get_key_manager().public_key(db, custody.key_ref)
    assert key.public_key, "signed with the custody wallet's managed key"
    assert (
        verify(key.algorithm, key.public_key, b"tampered", bytes.fromhex(transfer.signature))
        is False
    )


async def test_insufficient_funds_and_simulated_failures(db: AsyncSession) -> None:
    gateway = get_gateway(Chain.ARC)
    (fees, _gas) = await bootstrap_platform(db, Chain.ARC)
    source = await custody_ref(db, fees.custody_wallet_id)
    with pytest.raises(state.SimulatedChainError, match="insufficient"):
        await gateway.transfers.send(db, source, ARC_PAYOUT, "", usdc(Chain.ARC, 1), "k2")

    await state.credit(db, Chain.ARC, source.address, "USDC", 10)
    await platform_settings.set(db, SIM_FAILURE_RATE, 1.0, reason="tests")
    ref = await gateway.transfers.send(db, source, ARC_PAYOUT, "", usdc(Chain.ARC, 10), "k3")
    status = await gateway.transfers.get(db, ref)

    assert status.state == TransferState.FAILED
    refunded = await state.balance_row(db, Chain.ARC, source.address, "USDC")
    assert refunded is not None and int(refunded.balance_base) == 10, "the sender gets it back"


async def test_stellar_transfer_without_a_trustline_fails(db: AsyncSession) -> None:
    gateway = get_gateway(Chain.STELLAR)
    (fees, _gas) = await bootstrap_platform(db, Chain.STELLAR)
    source = await custody_ref(db, fees.custody_wallet_id)
    await state.credit(db, Chain.STELLAR, source.address, "USDC", 100)
    stranger = (await custody_ref(db, _gas.custody_wallet_id)).address
    row = await state.balance_row(db, Chain.STELLAR, stranger, "USDC")
    assert row is not None
    await db.delete(row)
    await db.flush()

    ref = await gateway.transfers.send(db, source, stranger, "", usdc(Chain.STELLAR, 100), "k4")
    status = await gateway.transfers.get(db, ref)

    assert status.state == TransferState.FAILED and "trustline" in (status.error or "")


# ── Readiness and payout addresses ────────────────────────────────────────────


@pytest.fixture
async def agent(db: AsyncSession) -> Agent:
    owner = User(
        email=f"{uuid.uuid4().hex[:6]}@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
    )
    db.add(owner)
    await db.flush()
    agent = Agent(
        owner_id=owner.id,
        name="Payee",
        slug=f"payee-{uuid.uuid4().hex[:6]}",
        description="d",
        base_url="https://payee.example",
        status=AgentStatus.ACTIVE,
    )
    db.add(agent)
    await db.flush()
    return agent


async def a_solana_address(db: AsyncSession) -> str:
    """A well-formed Solana address with no token account yet."""
    ref = await get_gateway(Chain.SOLANA).wallets.create_wallet(db, label="external")
    for token in ("USDC", "SOL"):
        row = await state.balance_row(db, Chain.SOLANA, ref.address, token)
        if row is not None:
            await db.delete(row)
    await db.flush()
    return ref.address


async def test_payout_readiness_goes_ready_after_funding_and_recheck(
    db: AsyncSession, agent: Agent
) -> None:
    address = await a_solana_address(db)

    payout = await add_address(db, agent.id, chain="SOLANA", address=address)

    assert payout.readiness_status == ReadinessStatus.NOT_READY
    assert "token account" in payout.readiness_detail
    assert await payable_chains(db, agent.id) == []

    await state.credit(db, Chain.SOLANA, address, "USDC", 0)  # what Simulate → Fund does
    await check_readiness(db, payout)

    assert payout.readiness_status == ReadinessStatus.READY
    assert await payable_chains(db, agent.id) == [Chain.SOLANA]
    checks = await db.scalars(
        select(PayoutReadinessCheck).where(PayoutReadinessCheck.payout_address_id == payout.id)
    )
    assert [c.status for c in checks] == [ReadinessStatus.NOT_READY, ReadinessStatus.READY]


async def test_stellar_needs_an_account_and_a_trustline(db: AsyncSession, agent: Agent) -> None:
    ref = await get_gateway(Chain.STELLAR).wallets.create_wallet(db, label="external")
    for token in ("USDC", "XLM"):
        row = await state.balance_row(db, Chain.STELLAR, ref.address, token)
        if row is not None:
            await db.delete(row)
    await db.flush()

    payout = await add_address(db, agent.id, chain="STELLAR", address=ref.address)
    assert "doesn't exist" in payout.readiness_detail
    await state.credit(db, Chain.STELLAR, ref.address, "XLM", 10_000_000)
    await check_readiness(db, payout)
    assert "trustline" in payout.readiness_detail
    await state.balance_row(db, Chain.STELLAR, ref.address, "USDC", create=True)
    await check_readiness(db, payout)
    assert payout.readiness_status == ReadinessStatus.READY


async def test_replacing_keeps_history_with_one_active_row(db: AsyncSession, agent: Agent) -> None:
    first = await add_address(db, agent.id, chain="ARC", address=ARC_PAYOUT)
    other = "0x" + "ab" * 20
    second = await replace_address(db, agent.id, first.id, address=other)

    active = await active_addresses(db, agent.id)
    assert [p.id for p in active] == [second.id]
    assert second.address == normalize_evm(other)
    history = await address_history(db, agent.id)
    assert {p.id for p in history} == {first.id, second.id}
    assert first.replaced_at is not None

    db.add(AgentPayoutAddress(agent_id=agent.id, chain=Chain.ARC, token="USDC", address=ARC_PAYOUT))
    with pytest.raises(IntegrityError):
        await db.flush()


async def test_removing_the_last_ready_address_leaves_no_payable_chain(
    db: AsyncSession, agent: Agent
) -> None:
    payout = await add_address(db, agent.id, chain="ARC", address=ARC_PAYOUT)
    assert await payable_chains(db, agent.id) == [Chain.ARC]

    await remove_address(db, agent.id, payout.id)

    assert await payable_chains(db, agent.id) == []
    with pytest.raises(PayoutAddressError):
        await remove_address(db, agent.id, payout.id)


@pytest.mark.parametrize(
    ("chain", "address", "message"),
    [
        ("DOGE", ARC_PAYOUT, "Unknown chain"),
        ("ARC", "0x123", "40 hex"),
        ("SOLANA", ARC_PAYOUT, "SOLANA"),
    ],
)
async def test_bad_payout_addresses_are_refused(
    db: AsyncSession, agent: Agent, chain: str, address: str, message: str
) -> None:
    with pytest.raises(PayoutAddressError, match=message):
        await add_address(db, agent.id, chain=chain, address=address)


# ── Invoices on the chain layer ───────────────────────────────────────────────


async def test_invoice_uses_pooled_escrow_and_confirms_by_balance(
    factory: Factory, db: AsyncSession, agent: Agent
) -> None:
    await add_address(db, agent.id, chain="ARC", address=ARC_PAYOUT)
    session = Session(user_id=agent.owner_id, phase=SessionPhase.IN_JOB, agent_id=agent.id)
    db.add(session)
    await db.flush()
    job = Job(
        session_id=session.id,
        seq=1,
        buyer_id=agent.owner_id,
        agent_id=agent.id,
        status=JobStatus.CREATED,
        arguments={},
    )
    db.add(job)
    await db.commit()
    service = InvoiceService(factory)

    created = await service.create_invoice(
        session_id=str(session.id),
        job_id=str(job.id),
        payer_user_id=str(agent.owner_id),
        service_agent_id=str(agent.id),
        amount="0.5",
        description="Summary",
    )

    invoice = created.invoice
    assert created.target.chain == Chain.ARC and created.request.amount == "0.5"
    assert created.request.uri.startswith("ethereum:")
    assert invoice.payee_wallet_address == ARC_PAYOUT
    assert (invoice.amount, invoice.marketplace_fee, invoice.agent_payout) == (
        Decimal("0.5"),
        Decimal("0.025"),
        Decimal("0.475"),
    )
    assert not await service.confirm_payment(str(invoice.id))

    async with factory() as other:
        await state.record_transfer(
            other,
            chain=Chain.ARC,
            from_address="0x" + "11" * 20,
            to_address=created.target.address,
            to_ref="",
            token="USDC",
            amount=500_000,
            external=True,
        )
        await other.commit()

    assert await service.confirm_payment(str(invoice.id))
    async with factory() as check:
        paid = await check.get(Invoice, invoice.id)
        assert paid is not None and paid.status == InvoiceStatus.PENDING_RELEASE


async def test_expired_invoices_release_their_escrow(
    factory: Factory, db: AsyncSession, agent: Agent
) -> None:
    await add_address(db, agent.id, chain="ARC", address=ARC_PAYOUT)
    session = Session(user_id=agent.owner_id, phase=SessionPhase.IN_JOB, agent_id=agent.id)
    db.add(session)
    await db.flush()
    job = Job(
        session_id=session.id, seq=1, buyer_id=agent.owner_id, agent_id=agent.id, arguments={}
    )
    db.add(job)
    await db.commit()
    service = InvoiceService(factory)
    created = await service.create_invoice(
        session_id=str(session.id),
        job_id=str(job.id),
        payer_user_id=str(agent.owner_id),
        service_agent_id=str(agent.id),
        amount="1",
        description="x",
    )
    async with factory() as other:
        row = await other.get(Invoice, created.invoice.id)
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await other.commit()

    assert await service.expire_unpaid_invoices() == 1
    async with factory() as check:
        escrow = await check.get(EscrowWallet, created.target.escrow_wallet_id)
        assert escrow is not None and escrow.status == EscrowWalletStatus.COOLDOWN


# ── Dev routes ────────────────────────────────────────────────────────────────


@pytest.fixture
async def dev_client(
    factory: Factory, db: AsyncSession, agent: Agent
) -> AsyncIterator[httpx.AsyncClient]:
    async def session_override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_caller_user] = lambda: agent
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as http:
        yield http
    app.dependency_overrides.clear()


async def test_dev_routes_fund_trustline_and_deposit(
    dev_client: httpx.AsyncClient, factory: Factory, db: AsyncSession
) -> None:
    ref = await get_gateway(Chain.STELLAR).wallets.create_wallet(db, label="external")
    for token in ("USDC", "XLM"):
        row = await state.balance_row(db, Chain.STELLAR, ref.address, token)
        assert row is not None
        await db.delete(row)
    await db.commit()
    stellar = ref.address

    early = await dev_client.post("/api/dev/simulate/trustline", json={"address": stellar})
    assert early.status_code == 409, "the account needs XLM first"
    funded = await dev_client.post(
        "/api/dev/simulate/fund",
        json={"chain": "STELLAR", "address": stellar, "token": "XLM", "amount": "5"},
    )
    assert funded.json()["funded"] == "5"
    opened = await dev_client.post("/api/dev/simulate/trustline", json={"address": stellar})
    assert opened.status_code == 200
    bad = await dev_client.post(
        "/api/dev/simulate/fund",
        json={"chain": "STELLAR", "address": stellar, "token": "USDC", "amount": "1.00000001"},
    )
    assert bad.status_code == 422, "more decimals than the token has"

    deposit = await dev_client.post(
        "/api/dev/simulate/deposit",
        json={"chain": "STELLAR", "to_address": stellar, "to_ref": "7", "amount": "2.5"},
    )
    body: dict[str, Any] = deposit.json()
    assert body["status"] == "PENDING" and body["amount"] == "2.5"
    async with factory() as check:
        transfer = await check.get(SimTransfer, uuid.UUID(body["transferId"]))
        assert transfer is not None and transfer.external and transfer.to_ref == "7"
        await state.confirm_due(check)
        await check.commit()
    async with factory() as check:
        row = await state.balance_row(check, Chain.STELLAR, stellar, "USDC")
        assert row is not None and int(row.balance_base) == 25_000_000
