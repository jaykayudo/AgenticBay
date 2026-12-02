"""Phase 10: funded services on the simulated chain.

Tiers and caps (D-47), the capabilities `funding` block, PRINCIPAL invoice lines
and their four cap checks, release on PAID (D-17, no platform fee: D-18), top-ups
(D-49), refunds and disputes that leave released principal alone (D-53), the
spend report, and the admin tier change.

Amounts: a 10 USDC service fee (P = 0.5 at 5 %), 100 USDC of principal and a flat
network fee N = 0.01 per release: the agent gets PR − N = 99.99 at once and
S − P − N = 9.49 on acceptance.
"""

from __future__ import annotations

import os
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.platform_settings import (
    FEES_PLATFORM_FEE_BPS_BY_TIER,
    PRINCIPAL_CAP_PER_USER_PER_DAY,
    TIER_CAP_OVERRIDES,
    platform_settings,
)
from app.main import app
from app.models.admin import AdminAuditLog, AdminRole
from app.models.agents import Agent, AgentAction, AgentTier
from app.models.disputes import DisputeOutcome
from app.models.invoices import (
    Invoice,
    InvoiceItemKind,
    InvoiceStatus,
    RefundAddressSource,
    ReleasePolicy,
)
from app.models.jobs import CancelOutcome, Job, JobStatus
from app.models.sessions import MessageDirection, SessionMessage
from app.models.transfers import HOLD_PAYOUT_ADDRESS, TransferKind, TransferStatus
from app.payments.accounts import NETWORK_FEE_DUE_SUB_REF
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain
from app.payments.invoices import (
    PRINCIPAL_CAP_EXCEEDED,
    CreatedInvoice,
    InvoiceError,
    InvoiceService,
    ItemRequest,
)
from app.payments.payout import add_address
from app.payments.refunds import sweep_network_fees
from app.payments.release import ReleaseService
from app.payments.tiers import TierPolicy, formula_cap, funding_summary
from app.services.capabilities import CapabilitiesError, check_funding, parse_capabilities
from app.sessions.jobs import JobService
from tests.admin_helpers import admin_client, signed_in_admin
from tests.test_payments.conftest import make_job
from tests.test_payments.test_payouts_refunds_disputes import (
    AGENT_ARC,
    PRICE,
    REFUND_ARC,
    SCALE,
    N,
    P,
    S,
    accept,
    admin,
    deposit,
    disputed,
    drain,
    fees_address,
    ledger,
    no_drift,
    notified,
    platform,
    quiet,
    reload,
    resolve,
    sim,
    transfers,
)

__all__ = ["quiet"]  # the autouse fixture: no broker, no real Redis

Factory = async_sessionmaker[AsyncSession]

PR = 100_000_000  # 100 USDC of principal on Arc


# ── Helpers ───────────────────────────────────────────────────────────────────


async def funded(
    factory: Factory,
    job: Job,
    *,
    tier: AgentTier = AgentTier.LEVEL_2,
    max_principal: str = "500",
) -> None:
    """Make the job's agent `tier` and its action funded up to `max_principal`."""
    async with factory() as s:
        agent = await s.get(Agent, job.agent_id)
        assert agent is not None
        agent.tier = tier
        action = await s.scalar(select(AgentAction).where(AgentAction.agent_id == agent.id))
        assert action is not None
        action.funding = {"required": True, "max_principal": max_principal, "purpose": "purchase"}
        await s.commit()


async def invoice_for(
    factory: Factory,
    job: Job,
    *,
    fee: str | None = PRICE,
    principal: str | None = "100",
    chain: Chain = Chain.ARC,
    replacing: list[uuid.UUID] | None = None,
) -> CreatedInvoice:
    items = []
    if fee is not None:
        items.append(ItemRequest(InvoiceItemKind.SERVICE_FEE, fee, "USDC"))
    if principal is not None:
        items.append(ItemRequest(InvoiceItemKind.PRINCIPAL, principal, "USDC"))
    async with factory() as s:
        row = await s.get(Job, job.id)
        assert row is not None
        created = await InvoiceService(s).create(
            row,
            chain=chain,
            items=items,
            action="summarize",
            description=None,
            replacing=replacing or (),
        )
        if row.status == JobStatus.CREATED:
            row.status = JobStatus.AWAITING_PAYMENT
        await s.commit()
        return created


async def refused(factory: Factory, job: Job, **kw: Any) -> InvoiceError:
    with pytest.raises(InvoiceError) as caught:
        await invoice_for(factory, job, **kw)
    return caught.value


async def funded_job(
    factory: Factory,
    db: AsyncSession,
    *,
    chain: Chain = Chain.ARC,
    payout: str | None = AGENT_ARC,
) -> tuple[Job, Invoice]:
    """A LEVEL_2 agent's funded job, its invoice (fee + principal) paid in full."""
    job = await make_job(db, price=PRICE, chain=chain.value)
    await funded(factory, job)
    if payout is not None:
        async with factory() as s:
            await add_address(s, job.agent_id, chain=chain, address=payout)
            await s.commit()
    created = await invoice_for(factory, job, chain=chain)
    await deposit(factory, created, (S + PR) * SCALE[chain])
    await drain(factory, chain)
    return job, await reload(factory, Invoice, created.invoice.id)


async def refund_to(factory: Factory, invoice: Invoice) -> None:
    """The user confirmed a refund address for the invoice."""
    async with factory() as s:
        row = await s.get(Invoice, invoice.id)
        assert row is not None
        row.refund_address = REFUND_ARC
        row.refund_address_source = RefundAddressSource.CONFIRMED
        await s.commit()


async def to_peer(factory: Factory, job: Job, direction: MessageDirection) -> list[dict[str, Any]]:
    async with factory() as s:
        rows = await s.scalars(
            select(SessionMessage)
            .where(
                SessionMessage.session_id == job.session_id,
                SessionMessage.direction == direction,
            )
            .order_by(SessionMessage.seq)
        )
        return [r.payload for r in rows]


# ── Tiers and caps (D-47) ─────────────────────────────────────────────────────


async def test_caps_follow_the_formula_and_overrides(factory: Factory) -> None:
    async with factory() as s:
        policy = TierPolicy(s)
        caps = [await policy.principal_cap(t) for t in AgentTier]
        assert caps[:4] == [Decimal(0), Decimal(500), Decimal(750), Decimal(1125)]

        await platform_settings.set(s, TIER_CAP_OVERRIDES, {"LEVEL_4": "2000"}, reason="t")
        await platform_settings.set(s, FEES_PLATFORM_FEE_BPS_BY_TIER, {"LEVEL_3": 400}, reason="t")
        await s.commit()
        assert await policy.principal_cap(AgentTier.LEVEL_4) == Decimal(2000)
        assert await policy.principal_cap(AgentTier.LEVEL_5) == formula_cap(
            Decimal(500), Decimal(50), 5
        )
        assert await policy.platform_fee_bps(AgentTier.LEVEL_3) == 400
        assert await policy.platform_fee_bps(AgentTier.LEVEL_2) == 500
        rows = {r.tier: r for r in await policy.table()}
    assert rows[AgentTier.LEVEL_4].overridden and not rows[AgentTier.LEVEL_3].overridden
    assert rows[AgentTier.LEVEL_1].principal_cap == 0


def _document(max_principal: str = "500") -> dict[str, Any]:
    return {
        "schema_version": 2,
        "message": "I buy things",
        "actions": [
            {
                "command": "buy",
                "description": "Buy it",
                "pricing": {"model": "FIXED", "amount": "1", "token": "USDC"},
                "accepted_payment": [{"chain": "ARC", "token": "USDC"}],
                "funding": {"required": True, "max_principal": max_principal},
            }
        ],
    }


def test_only_level_2_and_up_may_declare_funding_within_the_cap() -> None:
    capabilities = parse_capabilities(_document())
    assert capabilities.actions[0].funding == {
        "required": True,
        "max_principal": "500",
        "purpose": "",
    }
    with pytest.raises(CapabilitiesError, match="LEVEL_2 or above"):
        check_funding(capabilities, AgentTier.LEVEL_1, Decimal(0))
    check_funding(capabilities, AgentTier.LEVEL_2, Decimal(500))
    with pytest.raises(CapabilitiesError, match="above this agent's LEVEL_2 cap"):
        check_funding(parse_capabilities(_document("600")), AgentTier.LEVEL_2, Decimal(500))
    free = _document()
    free["actions"][0]["pricing"] = None
    with pytest.raises(CapabilitiesError, match="needs a price"):
        parse_capabilities(free)


async def test_search_shows_tier_and_cap(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db, price=PRICE)
    async with factory() as s:
        actions = list(
            await s.scalars(select(AgentAction).where(AgentAction.agent_id == job.agent_id))
        )
        assert await funding_summary(s, AgentTier.LEVEL_1, actions) == {
            "tier": "LEVEL_1",
            "funded": False,
            "principal_cap": None,
        }
    await funded(factory, job, tier=AgentTier.LEVEL_3)
    async with factory() as s:
        actions = list(
            await s.scalars(select(AgentAction).where(AgentAction.agent_id == job.agent_id))
        )
        assert await funding_summary(s, AgentTier.LEVEL_3, actions) == {
            "tier": "LEVEL_3",
            "funded": True,
            "principal_cap": "750",
        }


# ── Principal invoices ────────────────────────────────────────────────────────


async def test_a_principal_line_has_no_platform_fee_and_its_own_network_fee(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job = await make_job(db, price=PRICE)
    await funded(factory, job)

    created = await invoice_for(factory, job)

    items = {i.kind: i for i in created.invoice.items}
    fee, principal = items[InvoiceItemKind.SERVICE_FEE], items[InvoiceItemKind.PRINCIPAL]
    assert (int(fee.platform_fee_base), int(fee.network_fee_base)) == (P, N)
    assert fee.release_policy == ReleasePolicy.ON_ACCEPTANCE
    assert (principal.fee_rate_bps, int(principal.platform_fee_base)) == (0, 0)
    assert (int(principal.network_fee_base), principal.release_policy) == (
        N,
        ReleasePolicy.ON_DEPOSIT,
    )
    assert int(created.invoice.total_base) == S + PR


async def test_principal_needs_a_funded_action_and_a_funded_tier(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job = await make_job(db, price=PRICE)

    assert (await refused(factory, job)).code == "FUNDING_NOT_SUPPORTED"
    await funded(factory, job, tier=AgentTier.LEVEL_1)
    assert (await refused(factory, job)).code == PRINCIPAL_CAP_EXCEEDED


@pytest.mark.parametrize(
    ("max_principal", "tier", "principal", "says"),
    [
        ("50", AgentTier.LEVEL_2, "60", "max_principal"),
        ("1000", AgentTier.LEVEL_2, "600", "LEVEL_2 cap of 500"),
        ("1000", AgentTier.LEVEL_3, "750", None),
    ],
)
async def test_principal_stays_within_the_action_and_tier_caps(
    factory: Factory,
    db: AsyncSession,
    max_principal: str,
    tier: AgentTier,
    principal: str,
    says: str | None,
) -> None:
    await platform(factory)
    job = await make_job(db, price=PRICE)
    await funded(factory, job, tier=tier, max_principal=max_principal)

    if says is None:
        await invoice_for(factory, job, principal=principal)
        return
    error = await refused(factory, job, principal=principal)
    assert error.code == PRINCIPAL_CAP_EXCEEDED and says in error.message


async def test_the_job_and_the_day_caps_count_every_live_principal(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job = await make_job(db, price=PRICE)
    await funded(factory, job)
    first = await invoice_for(factory, job, principal="300")

    over_job = await refused(factory, job, fee=None, principal="250")
    assert "would hold 550" in over_job.message
    # A replacement doesn't count the invoice it replaces
    await invoice_for(factory, job, principal="450", replacing=[first.invoice.id])
    async with factory() as s:
        await InvoiceService(s).cancel(await s.get(Invoice, first.invoice.id))  # type: ignore[arg-type]
        await platform_settings.set(s, PRINCIPAL_CAP_PER_USER_PER_DAY, "460", reason="t")
        await s.commit()

    over_day = await refused(factory, job, fee=None, principal="20")
    assert over_day.code == PRINCIPAL_CAP_EXCEEDED and "daily limit of 460" in over_day.message
    await invoice_for(factory, job, fee=None, principal="10")


# ── Release on PAID (D-17) ────────────────────────────────────────────────────


async def test_principal_reaches_the_agent_at_once_and_the_fee_waits(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await funded_job(factory, db)

    (release,) = await transfers(factory, kind=TransferKind.PRINCIPAL_RELEASE)
    assert (release.status, int(release.amount_base)) == (TransferStatus.CONFIRMED, PR - N)
    assert await sim(factory, Chain.ARC, AGENT_ARC) == PR - N
    assert invoice.status == InvoiceStatus.PAID, "the service fee waits for acceptance"
    assert await transfers(factory, kind=TransferKind.ESCROW_RELEASE) == []
    escrow = invoice.deposit_target.address
    assert await ledger(factory, escrow, f"invoice:{invoice.id}") == S
    assert await ledger(factory, escrow, NETWORK_FEE_DUE_SUB_REF) == N
    to_service = await to_peer(factory, job, MessageDirection.ORC_TO_SA)
    released = next(m for m in to_service if m.get("type") == "PRINCIPAL_RELEASED")["data"]
    assert (released["invoice_id"], released["amount"], released["principal"]) == (
        str(invoice.id),
        "99.99",
        "100",
    )
    assert released["tx_hash"] == release.tx_hash
    to_user = await to_peer(factory, job, MessageDirection.ORC_TO_UA)
    assert any(m.get("type") == "PRINCIPAL_RELEASED" for m in to_user)
    assert "principal_released" in await notified(factory)

    await accept(factory, job)
    await drain(factory)
    assert await sweep_network_fees(factory=factory) == 1
    await drain(factory)

    fees = await fees_address(factory)
    assert await sim(factory, Chain.ARC, AGENT_ARC) == PR - N + S - P - N
    assert (
        await ledger(factory, fees, "platform_fee"),
        await ledger(factory, fees, "network_fee"),
    ) == (P, 2 * N), "no platform fee on principal"
    assert await ledger(factory, escrow, f"invoice:{invoice.id}") == 0
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.DISBURSED
    assert (await reload(factory, Job, job.id)).status == JobStatus.SETTLED
    await no_drift(factory)


async def test_a_top_up_is_released_on_its_own_while_the_job_runs(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, _ = await funded_job(factory, db)
    assert (await reload(factory, Job, job.id)).status == JobStatus.IN_PROGRESS

    top_up = await invoice_for(factory, job, fee=None, principal="50")
    await deposit(factory, top_up, 50_000_000)
    await drain(factory)

    paid = await reload(factory, Invoice, top_up.invoice.id)
    assert paid.status == InvoiceStatus.DISBURSED
    assert (await reload(factory, Job, job.id)).status == JobStatus.IN_PROGRESS, "not refunded"
    assert await sim(factory, Chain.ARC, AGENT_ARC) == PR - N + 50_000_000 - N
    assert len(await transfers(factory, kind=TransferKind.PRINCIPAL_RELEASE)) == 2

    await accept(factory, job)
    await drain(factory)
    assert (await reload(factory, Job, job.id)).status == JobStatus.SETTLED
    await no_drift(factory)


# ── Refunds and disputes leave released principal alone ───────────────────────


async def test_cancel_refund_all_refunds_only_what_is_still_in_escrow(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory)
    job, invoice = await funded_job(factory, db)
    await refund_to(factory, invoice)

    async with factory() as s:
        await ReleaseService(s).refund_job(job.id, CancelOutcome.REFUND_ALL)
        await s.commit()
    await drain(factory)

    (refund,) = await transfers(factory, kind=TransferKind.REFUND)
    assert int(refund.amount_base) == S - N, "the released principal is the agent's"
    assert await sim(factory, Chain.ARC, AGENT_ARC) == PR - N
    assert (await reload(factory, Invoice, invoice.id)).status == InvoiceStatus.REFUNDED
    await no_drift(factory)


async def test_a_held_principal_is_cancelled_and_refunded(
    factory: Factory, db: AsyncSession
) -> None:
    await platform(factory, Chain.STELLAR)
    agent_address = stellar_address(os.urandom(32))  # no account: can't receive
    job, invoice = await funded_job(factory, db, chain=Chain.STELLAR, payout=agent_address)
    (held,) = await transfers(factory, kind=TransferKind.PRINCIPAL_RELEASE)
    assert (held.status, held.hold_reason) == (TransferStatus.HELD, HOLD_PAYOUT_ADDRESS)

    async with factory() as s:
        await ReleaseService(s).refund_job(job.id, CancelOutcome.REFUND_ALL)
        await s.commit()
    await drain(factory, Chain.STELLAR)

    assert (await reload(factory, type(held), held.id)).status == TransferStatus.CANCELLED
    (refund,) = await transfers(factory, kind=TransferKind.REFUND)
    assert int(refund.amount_base) == (S + PR - N) * 10
    assert await sim(factory, Chain.STELLAR, agent_address) == 0


async def test_a_dispute_splits_only_the_service_fee(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, invoice = await funded_job(factory, db)
    await refund_to(factory, invoice)
    dispute_id = await disputed(factory, job)
    finance = await admin(factory, "fin@ops.io", AdminRole.FINANCE)

    await resolve(factory, dispute_id, finance, DisputeOutcome.FULL_TO_USER, "0", PRICE)
    await drain(factory)

    (refund,) = await transfers(factory, kind=TransferKind.DISPUTE_REFUND)
    assert int(refund.amount_base) == S - N
    assert await sim(factory, Chain.ARC, AGENT_ARC) == PR - N, "released principal stays"
    assert await ledger(factory, invoice.deposit_target.address, f"invoice:{invoice.id}") == 0
    await no_drift(factory)


# ── Spend report and the admin tier change ────────────────────────────────────


async def test_the_spend_report_is_stored_and_shown(factory: Factory, db: AsyncSession) -> None:
    await platform(factory)
    job, _ = await funded_job(factory, db)
    report = {"items": [{"description": "Dataset", "amount": "99.99", "receipt_url": "https://r"}]}

    async with factory() as s:
        await JobService(s).deliver(job.id, {"message": "bought"}, report)
        await s.commit()

    assert (await reload(factory, Job, job.id)).spend_report == report
    done = [
        m
        for m in await to_peer(factory, job, MessageDirection.ORC_TO_UA)
        if m["type"] == "JOB_DONE"
    ]
    assert done[-1]["data"]["spend_report"] == report


async def test_finance_changes_a_tier_and_ops_cannot(factory: Factory, db: AsyncSession) -> None:
    job = await make_job(db, price=PRICE)
    _, ops = await signed_in_admin(db, "ops@ops.io", AdminRole.OPS)
    _, fin = await signed_in_admin(db, "fin@ops.io", AdminRole.FINANCE)
    await db.commit()

    try:
        async with admin_client(db) as http:
            url = f"/api/admin/agents/{job.agent_id}/tier"
            denied = await http.put(url, json={"tier": "LEVEL_2"}, headers=ops)
            promoted = await http.put(
                url, json={"tier": "LEVEL_3", "reason": "Reviewed"}, headers=fin
            )
            tiers = await http.get("/api/admin/tiers", headers=ops)
        await db.commit()
    finally:
        app.dependency_overrides.clear()

    assert denied.status_code == 403
    assert promoted.status_code == 200, promoted.text
    assert promoted.json() == {
        "agentId": str(job.agent_id),
        "previousTier": "LEVEL_1",
        "tier": "LEVEL_3",
        "funded": False,
        "principalCap": "750",
    }
    assert [t["principalCap"] for t in tiers.json()][:3] == ["0", "500", "750"]
    async with factory() as s:
        assert (await s.get(Agent, job.agent_id)).tier == AgentTier.LEVEL_3  # type: ignore[union-attr]
        audit = await s.scalar(
            select(AdminAuditLog).where(AdminAuditLog.action == "agent.tier_change")
        )
    assert audit is not None and audit.after == {"tier": "LEVEL_3", "reason": "Reviewed"}
    assert "tier_changed" in await notified(factory)
