"""Register-then-verify onboarding and the owner/admin status rules (C4)."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import AgentStatus
from app.schemas.agents import AgentSubmitRequest, AgentUpdateRequest
from app.services.agent_probe import ConnectCheckResult
from app.services.agent_service import AgentService, AgentStateError, AgentWallet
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
            capabilities={"message": "caps"},
            connect=ConnectCheckResult(True, True, True, None, "probe-x", 5.0),
        )


class FakeWallets:
    async def create_wallet(self, *, agent_name: str) -> AgentWallet:
        return AgentWallet(circle_wallet_id="cw-1", wallet_address="0xAGENT")


class FakeVectors:
    async def index_agent(self, payload: dict) -> str:
        return f"emb-{payload['id']}"

    async def remove_agent(self, agent_id: str) -> None:
        return None


def service(db: AsyncSession, validator: FakeValidator | None = None) -> AgentService:
    return AgentService(
        db,
        validator=validator or FakeValidator(),  # type: ignore[arg-type]
        wallet_service=FakeWallets(),  # type: ignore[arg-type]
        vector_service=FakeVectors(),  # type: ignore[arg-type]
    )


async def test_submit_registers_a_draft_without_probing(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    validator = FakeValidator()
    payload = AgentSubmitRequest(
        name="Summarizer", description="Summarises", baseUrl="https://summ.example.com/"
    )

    agent = await service(db_session, validator).submit_agent(owner, payload)

    assert agent.status == AgentStatus.DRAFT
    assert agent.base_url == "https://summ.example.com"
    assert agent.orchestrator_api_key
    assert agent.capabilities_cache is None
    assert validator.verified == []


async def test_verify_uses_the_listing_key_and_moves_to_pending(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)
    validator = FakeValidator()

    verified = await service(db_session, validator).verify_agent(owner, agent.id)

    assert validator.verified == [(agent.base_url, agent.orchestrator_api_key)]
    assert verified.status == AgentStatus.PENDING
    assert verified.capabilities_cache == {"message": "caps"}
    assert verified.agent_version == "3.1.0"


async def test_failed_verification_keeps_the_draft(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)

    with pytest.raises(AgentValidationError):
        await service(db_session, FakeValidator(error="no dial-back")).verify_agent(
            owner, agent.id
        )

    assert agent.status == AgentStatus.DRAFT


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
    ("current", "target"),
    [(AgentStatus.ACTIVE, AgentStatus.PAUSED), (AgentStatus.PAUSED, AgentStatus.ACTIVE)],
)
async def test_owner_can_pause_and_resume(
    db_session: AsyncSession, current: AgentStatus, target: AgentStatus
) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=current)

    updated = await service(db_session).set_status(owner, agent.id, target)

    assert updated.status == target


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
    reviews = ReviewService(db_session, vector_service=FakeVectors())  # type: ignore[arg-type]

    with pytest.raises(AgentReviewStateError):
        await reviews.approve_agent(agent.id, admin)
    with pytest.raises(AgentReviewStateError):
        await reviews.reject_agent(agent.id, admin, "no")
