"""Records for the admin console walkthrough (tests/e2e/admin.spec.ts).

Run from backend/ against the e2e LOCAL database:
    uv run python -c "exec(open('../web/tests/e2e/seed_admin.py').read())"
Prints one JSON line: the ids the spec works on.
"""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.agents import (
    Agent,
    AgentAction,
    AgentStatus,
    AgentTier,
    AgentTierReview,
    TierReviewStatus,
)
from app.models.deposits import (
    ChainDeposit,
    DepositConfirmation,
    DepositMatchStatus,
    DepositSource,
)
from app.models.disputes import Dispute, DisputeReason, DisputeStatus
from app.models.invoices import InvoiceItemKind
from app.models.jobs import Job, JobStatus
from app.models.ledger import LedgerAccount, LedgerAccountKind
from app.models.payments import AgentPayoutAddress, PlatformWallet, PlatformWalletPurpose
from app.models.sessions import Session, SessionPhase
from app.models.transfers import TransferKind, TransferStatus
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.invoices import InvoiceService, ItemRequest
from app.payments.transfer_engine import create_transfer

TAG = uuid.uuid4().hex[:8]
PAYOUT = "0x52908400098527886E0F7030069857D2E4169EE7"


def agent(owner: User, name: str, status: AgentStatus) -> Agent:
    a = Agent(
        owner_id=owner.id,
        name=name,
        slug=f"e2e-admin-{uuid.uuid4().hex[:8]}",
        description="An agent for the admin console walkthrough.",
        base_url=f"https://{uuid.uuid4().hex[:8]}.e2e-admin.test",
        status=status,
        categories=[],
        tags=[],
        pricing_summary={},
    )
    a.orchestrator_api_key = f"e2e-{uuid.uuid4().hex}"
    return a


async def main() -> dict[str, object]:
    async with AsyncSessionLocal() as db:
        owner = User(email=f"e2e-admin-owner-{TAG}@example.com", role=UserRole.BUYER, status=UserStatus.ACTIVE, email_verified=True)
        buyer = User(email=f"e2e-admin-buyer-{TAG}@example.com", role=UserRole.BUYER, status=UserStatus.ACTIVE, email_verified=True)
        db.add_all([owner, buyer])
        await db.flush()

        pending = agent(owner, f"E2E Review {TAG}", AgentStatus.PENDING)
        live = agent(owner, f"E2E Tiered {TAG}", AgentStatus.ACTIVE)
        db.add_all([pending, live])
        await db.flush()
        for a in (pending, live):
            db.add_all(
                [
                    AgentAction(
                        agent_id=a.id,
                        name="summarize",
                        description="Summarize a document",
                        input_schema={},
                        pricing={"model": "FIXED", "amount": "1", "token": "USDC"},
                        accepted_payment=[{"chain": "ARC", "token": "USDC"}],
                    ),
                    AgentPayoutAddress(
                        agent_id=a.id,
                        chain=Chain.ARC,
                        token="USDC",
                        address=PAYOUT,
                        readiness_status=ReadinessStatus.READY,
                    ),
                ]
            )
        db.add(
            AgentTierReview(
                agent_id=live.id,
                requested_tier=AgentTier.LEVEL_2,
                note="We'd like to offer funded services.",
                links=[],
                status=TierReviewStatus.PENDING,
            )
        )

        # A delivered job under dispute, with nothing paid (resolution moves no money)
        now = datetime.now(UTC)
        session = Session(user_id=buyer.id, agent_id=live.id, phase=SessionPhase.IN_JOB, job_count=2)
        db.add(session)
        await db.flush()
        disputed = Job(session_id=session.id, seq=1, buyer_id=buyer.id, agent_id=live.id, action="summarize", arguments={"document": "q3.pdf"}, status=JobStatus.DISPUTED, delivered_at=now)
        billed = Job(session_id=session.id, seq=2, buyer_id=buyer.id, agent_id=live.id, action="summarize", arguments={}, status=JobStatus.AWAITING_PAYMENT)
        db.add_all([disputed, billed])
        await db.flush()
        dispute = Dispute(
            job_id=disputed.id,
            opened_by_user_id=buyer.id,
            reason=DisputeReason.POOR_QUALITY,
            description="The summary missed the main point.",
            evidence={},
            status=DisputeStatus.UNDER_REVIEW,
            opened_at=now - timedelta(hours=2),
            review_started_at=now - timedelta(hours=1),
        )
        db.add(dispute)
        await db.commit()

        # An invoice and an orphan deposit paid to its address
        job = await db.get(Job, billed.id)
        assert job is not None
        created = await InvoiceService(db).create(
            job,
            chain=Chain.ARC,
            items=[ItemRequest(InvoiceItemKind.SERVICE_FEE, "1", "USDC")],
            action="summarize",
            description=None,
        )
        await db.commit()
        target = created.invoice.deposit_target
        assert target is not None
        deposit = ChainDeposit(
            chain=Chain.ARC,
            token="USDC",
            tx_hash=f"0xe2e{uuid.uuid4().hex}",
            to_address=target.address,
            to_ref=target.to_ref,
            from_address="0x" + "77" * 20,
            amount_base=created.invoice.total_base,
            block_time=now,
            source=DepositSource.SIMULATED,
            confirmation=DepositConfirmation.FINAL,
            match_status=DepositMatchStatus.ORPHAN,
        )
        db.add(deposit)

        # A failed transfer (1 base unit from FEES to GAS on Arc; harmless if retried)
        fees = await db.scalar(select(PlatformWallet).where(PlatformWallet.chain == Chain.ARC, PlatformWallet.purpose == PlatformWalletPurpose.FEES))
        gas = await db.scalar(select(PlatformWallet).where(PlatformWallet.chain == Chain.ARC, PlatformWallet.purpose == PlatformWalletPurpose.GAS))
        assert fees is not None and gas is not None, "run `wallets bootstrap-platform --chain ARC` first"
        transfer = await create_transfer(
            db,
            kind=TransferKind.GAS_FUNDING,
            source=fees.custody_wallet,
            token="USDC",
            to_address=gas.custody_wallet.address,
            to_ref=None,
            amount_base=1,
            idempotency_key=f"e2e-admin-{TAG}",
            ledger_type=None,
        )
        transfer.status = TransferStatus.FAILED
        transfer.attempts = 5
        transfer.last_error = "e2e: seeded failure"

        # Two book-only accounts for a ledger adjustment (four eyes with step-up)
        accounts = [
            LedgerAccount(chain=Chain.ARC, token="USDC", address=f"e2e-adjust-{TAG}-{i}", sub_ref="", kind=LedgerAccountKind.EXTERNAL)
            for i in (1, 2)
        ]
        db.add_all(accounts)
        await db.commit()
        return {
            "pendingAgent": {"id": str(pending.id), "name": pending.name},
            "tieredAgent": {"id": str(live.id), "name": live.name},
            "disputeId": str(dispute.id),
            "depositId": str(deposit.id),
            "invoiceId": str(created.invoice.id),
            "transferId": str(transfer.id),
            "accounts": [str(a.id) for a in accounts],
        }


print(json.dumps(asyncio.run(main())))
