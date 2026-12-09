"""Register-then-verify onboarding and the owner/admin status rules (C4)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent, AgentAction, AgentStatus
from app.payments.payout import active_addresses, add_address, payable_chains
from app.schemas.agents import AgentSubmitRequest, AgentUpdateRequest
from app.services.agent_probe import ConnectCheckResult
from app.services.agent_service import (
    AgentConflictError,
    AgentPayoutAddressError,
    AgentService,
    AgentStateError,
)
from app.services.agent_validator import AgentValidationError, AgentVerificationResult
from app.services.health_client import HealthCheckResult
from app.services.review_service import AgentReviewStateError, ReviewService
from tests.conftest import make_agent, make_user

HEALTHY = HealthCheckResult(
    healthy=True,
    ready=True,
    status="ok",
    reason=None,
    agent_version="3.1.0",
    active_sessions=0,
    response_time_ms=10.0,
)


CAPABILITIES = {
    "schema_version": 2,
    "message": "I can summarize documents.",
    "actions": [
        {
            "command": "summarize",
            "description": "Summarize a document",
            "pricing": {"model": "FIXED", "amount": "0.5", "token": "USDC"},
            "accepted_payment": [{"chain": "ARC", "token": "USDC"}],
        }
    ],
}


class FakeValidator:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.verified: list[tuple[str, str]] = []

    async def verify(self, base_url: str, orchestrator_key: str) -> AgentVerificationResult:
        self.verified.append((base_url, orchestrator_key))
        if self.error:
            raise AgentValidationError(self.error)
        return AgentVerificationResult(
            base_url=base_url,
            health=HEALTHY,
            capabilities=CAPABILITIES,
            connect=ConnectCheckResult(True, True, True, None, "probe-x", 5.0),
        )


ARC_ADDRESS = "0x52908400098527886E0F7030069857D2E4169EE7"


async def with_payout(db: AsyncSession, agent: Agent) -> None:
    await add_address(db, agent.id, chain="ARC", address=ARC_ADDRESS)


class FakeIndex:
    """Records index writes as (operation, agent id, status)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, uuid.UUID, AgentStatus | None]] = []

    async def index(self, agent: Agent) -> str:
        self.calls.append(("index", agent.id, agent.status))
        return str(agent.id)

    async def sync_status(self, agent: Agent) -> None:
        self.calls.append(("sync_status", agent.id, agent.status))

    async def remove(self, agent_id: uuid.UUID) -> None:
        self.calls.append(("remove", agent_id, None))


def service(
    db: AsyncSession, validator: FakeValidator | None = None, index: FakeIndex | None = None
) -> AgentService:
    return AgentService(
        db,
        validator=validator or FakeValidator(),  # type: ignore[arg-type]
        index_service=index or FakeIndex(),  # type: ignore[arg-type]
    )


async def test_submit_registers_a_draft_without_probing(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    validator = FakeValidator()
    index = FakeIndex()
    payload = AgentSubmitRequest(
        name="Summarizer", description="Summarises", baseUrl="https://summ.example.com/"
    )

    agent = await service(db_session, validator, index).submit_agent(owner, payload)

    assert agent.status == AgentStatus.DRAFT
    assert agent.base_url == "https://summ.example.com"
    assert agent.orchestrator_api_key
    assert agent.capabilities_cache is None
    assert validator.verified == []
    assert index.calls == [("index", agent.id, AgentStatus.DRAFT)]


async def test_verify_uses_the_listing_key_and_moves_to_pending(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    await with_payout(db_session, agent)
    validator = FakeValidator()
    index = FakeIndex()

    verified = await service(db_session, validator, index).verify_agent(owner, agent.id)

    assert validator.verified == [(agent.base_url, agent.orchestrator_api_key)]
    assert verified.status == AgentStatus.PENDING
    assert verified.capabilities_cache == CAPABILITIES
    (action,) = list(
        await db_session.scalars(
            select(AgentAction).where(
                AgentAction.agent_id == agent.id, AgentAction.is_active.is_(True)
            )
        )
    )
    assert (action.name, action.pricing["amount"], action.accepted_payment) == (
        "summarize",
        "0.5",
        [{"chain": "ARC", "token": "USDC"}],
    )
    assert verified.agent_version == "3.1.0"
    assert index.calls == [("sync_status", agent.id, AgentStatus.PENDING)]


async def test_failed_verification_keeps_the_draft(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    await with_payout(db_session, agent)

    with pytest.raises(AgentValidationError):
        await service(db_session, FakeValidator(error="no dial-back")).verify_agent(owner, agent.id)

    assert agent.status == AgentStatus.DRAFT


async def test_verify_needs_a_ready_payout_address_before_probing(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    validator = FakeValidator()

    with pytest.raises(AgentPayoutAddressError, match="Add a payout address"):
        await service(db_session, validator).verify_agent(owner, agent.id)

    assert validator.verified == [], "the protocol probe doesn't run first"
    assert agent.status == AgentStatus.DRAFT


async def test_submit_accepts_payout_addresses(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    payload = AgentSubmitRequest(
        name="Paid",
        description="d",
        baseUrl="https://paid.example.com/",
        payoutAddresses=[{"chain": "arc", "address": ARC_ADDRESS.lower()}],
    )

    agent = await service(db_session).submit_agent(owner, payload)

    (payout,) = await active_addresses(db_session, agent.id)
    assert payout.address == ARC_ADDRESS, "stored checksummed"
    assert [c.value for c in await payable_chains(db_session, agent.id)] == ["ARC"]


async def test_submit_rejects_a_malformed_payout_address(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    payload = AgentSubmitRequest(
        name="Bad",
        description="d",
        baseUrl="https://bad.example.com/",
        payoutAddresses=[{"chain": "SOLANA", "address": "not-base58-0OIl"}],
    )

    with pytest.raises(AgentPayoutAddressError, match="SOLANA"):
        await service(db_session).submit_agent(owner, payload)


@pytest.mark.parametrize("status", [AgentStatus.PENDING, AgentStatus.ACTIVE, AgentStatus.REJECTED])
async def test_only_drafts_can_be_verified(db_session: AsyncSession, status: AgentStatus) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=status)

    with pytest.raises(AgentStateError):
        await service(db_session).verify_agent(owner, agent.id)


async def test_changing_base_url_of_a_live_agent_reverifies(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.ACTIVE)
    validator = FakeValidator(error="unreachable")

    with pytest.raises(AgentValidationError):
        await service(db_session, validator).update_agent(
            owner, agent.id, AgentUpdateRequest(baseUrl="https://new.example.com")
        )

    assert validator.verified == [("https://new.example.com", agent.orchestrator_api_key)]
    assert agent.base_url == "https://agent.example.com"


async def test_changing_base_url_of_a_draft_does_not_probe(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    validator = FakeValidator()

    updated = await service(db_session, validator).update_agent(
        owner, agent.id, AgentUpdateRequest(baseUrl="https://new.example.com")
    )

    assert updated.base_url == "https://new.example.com"
    assert validator.verified == []


@pytest.mark.parametrize(
    "spelling",
    ["http://127.0.0.1:7002", "http://LOCALHOST:7002/", "http://[::1]:7002", "http://0.0.0.0:7002"],
)
async def test_one_endpoint_can_be_listed_once_however_it_is_spelled(
    db_session: AsyncSession, spelling: str
) -> None:
    owner = await make_user(db_session)
    await make_agent(db_session, owner.id, base_url="http://localhost:7002")

    with pytest.raises(AgentConflictError):
        await service(db_session).submit_agent(
            owner, AgentSubmitRequest(name="Copy", description="Same agent", baseUrl=spelling)
        )


async def test_moving_a_listing_onto_another_agents_endpoint_is_refused(
    db_session: AsyncSession,
) -> None:
    owner = await make_user(db_session)
    await make_agent(db_session, owner.id, base_url="https://taken.example.com")
    mine = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)

    with pytest.raises(AgentConflictError):
        await service(db_session).update_agent(
            owner, mine.id, AgentUpdateRequest(baseUrl="https://TAKEN.example.com:443/")
        )
    # its own endpoint, respelled, is fine
    updated = await service(db_session).update_agent(
        owner, mine.id, AgentUpdateRequest(baseUrl="https://Agent.Example.com/")
    )
    assert updated.base_url == "https://agent.example.com"


@pytest.mark.parametrize(
    ("current", "target"),
    [(AgentStatus.ACTIVE, AgentStatus.PAUSED), (AgentStatus.PAUSED, AgentStatus.ACTIVE)],
)
async def test_owner_can_pause_and_resume(
    db_session: AsyncSession, current: AgentStatus, target: AgentStatus
) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=current)
    index = FakeIndex()

    updated = await service(db_session, index=index).set_status(owner, agent.id, target)

    assert updated.status == target
    assert index.calls == [("sync_status", agent.id, target)]


@pytest.mark.parametrize(
    "current",
    [AgentStatus.DRAFT, AgentStatus.PENDING, AgentStatus.REJECTED, AgentStatus.SUSPENDED],
)
async def test_owner_cannot_self_activate_an_unreviewed_agent(
    db_session: AsyncSession, current: AgentStatus
) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=current)

    with pytest.raises(AgentStateError):
        await service(db_session).set_status(owner, agent.id, AgentStatus.ACTIVE)


@pytest.mark.parametrize("status", [AgentStatus.DRAFT, AgentStatus.ACTIVE, AgentStatus.REJECTED])
async def test_admin_reviews_only_pending_agents(
    db_session: AsyncSession, status: AgentStatus
) -> None:
    owner = await make_user(db_session)
    admin = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=status)
    reviews = ReviewService(
        db_session,
        index_service=FakeIndex(),  # type: ignore[arg-type]
    )

    with pytest.raises(AgentReviewStateError):
        await reviews.approve_agent(agent.id, admin)
    with pytest.raises(AgentReviewStateError):
        await reviews.reject_agent(agent.id, admin, "no")


async def test_admin_approve_and_reject_update_the_index_status(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    admin = await make_user(db_session)
    approved = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)
    rejected = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)
    index = FakeIndex()
    reviews = ReviewService(
        db_session,
        index_service=index,  # type: ignore[arg-type]
    )

    await reviews.approve_agent(approved.id, admin)
    await reviews.reject_agent(rejected.id, admin, "incomplete")

    assert index.calls == [
        ("index", approved.id, AgentStatus.ACTIVE),
        ("sync_status", rejected.id, AgentStatus.REJECTED),
    ]


async def test_categories_come_from_the_configured_list(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)

    with pytest.raises(AgentValidationError, match="Unknown category: Astrology"):
        await service(db_session).submit_agent(
            owner,
            AgentSubmitRequest(
                name="Stars",
                description="x",
                baseUrl="https://stars.example.com",
                categories=["Research", "Astrology"],
            ),
        )
    agent = await make_agent(db_session, owner.id, categories=["Retired"])
    # a category the agent already has may stay, even if it isn't offered any more
    updated = await service(db_session).update_agent(
        owner, agent.id, AgentUpdateRequest(categories=["Retired", "Data"])
    )
    assert updated.categories == ["Retired", "Data"]
