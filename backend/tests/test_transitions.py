"""StateMachine and transition() (GAP-DATA-07), on SQLite; concurrency is in tests_integration."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.transitions import InvalidTransition, StateMachine, transition
from app.models.agents import Agent, AgentStatus
from tests.conftest import make_agent, make_user

MACHINE = StateMachine(
    "agent",
    {
        AgentStatus.DRAFT: {AgentStatus.PENDING},
        AgentStatus.PENDING: {AgentStatus.ACTIVE, AgentStatus.REJECTED},
        AgentStatus.ACTIVE: {AgentStatus.PAUSED, AgentStatus.SUSPENDED},
        AgentStatus.PAUSED: {AgentStatus.ACTIVE},
    },
)


def test_sources_and_allowed() -> None:
    assert MACHINE.sources(AgentStatus.ACTIVE) == {AgentStatus.PENDING, AgentStatus.PAUSED}
    assert MACHINE.allowed(AgentStatus.DRAFT, AgentStatus.PENDING)
    assert not MACHINE.allowed(AgentStatus.DRAFT, AgentStatus.ACTIVE)


def test_check_rejects_undeclared_moves_and_unreachable_targets() -> None:
    with pytest.raises(InvalidTransition, match="DRAFT -> ACTIVE"):
        MACHINE.check([AgentStatus.DRAFT], AgentStatus.ACTIVE)
    with pytest.raises(InvalidTransition, match="nothing may move to DRAFT"):
        MACHINE.check(MACHINE.sources(AgentStatus.DRAFT), AgentStatus.DRAFT)


async def test_transition_moves_a_row_in_an_allowed_state(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)

    changed = await transition(db_session, Agent, agent.id, AgentStatus.ACTIVE, machine=MACHINE)

    await db_session.refresh(agent)
    assert changed and agent.status == AgentStatus.ACTIVE


async def test_second_run_is_a_no_op(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)

    first = await transition(db_session, Agent, agent.id, AgentStatus.REJECTED, machine=MACHINE)
    second = await transition(db_session, Agent, agent.id, AgentStatus.REJECTED, machine=MACHINE)

    assert (first, second) == (True, False)


async def test_from_states_narrows_the_sources(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)

    changed = await transition(
        db_session,
        Agent,
        agent.id,
        AgentStatus.ACTIVE,
        machine=MACHINE,
        from_states=[AgentStatus.PAUSED],
    )

    assert changed is False


async def test_illegal_from_state_raises_before_touching_the_row(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.DRAFT)

    with pytest.raises(InvalidTransition):
        await transition(
            db_session,
            Agent,
            agent.id,
            AgentStatus.ACTIVE,
            machine=MACHINE,
            from_states=[AgentStatus.DRAFT],
        )


async def test_extra_values_are_set_in_the_same_update(db_session: AsyncSession) -> None:
    owner = await make_user(db_session)
    agent = await make_agent(db_session, owner.id, status=AgentStatus.PENDING)

    await transition(
        db_session,
        Agent,
        agent.id,
        AgentStatus.REJECTED,
        machine=MACHINE,
        values={"review_notes": "incomplete"},
    )

    await db_session.refresh(agent)
    assert agent.review_notes == "incomplete"
