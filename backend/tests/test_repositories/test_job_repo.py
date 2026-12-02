import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.job_repo import JobRepository
from tests.conftest import make_agent, make_job, make_session, make_user

# ── get_by_session ────────────────────────────────────────────────────────────


async def test_get_by_session_returns_correct_jobs(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    agent = await make_agent(db_session, user.id)
    sess1 = await make_session(db_session, user.id)
    sess2 = await make_session(db_session, user.id)

    j1 = await make_job(db_session, sess1.id, user.id, agent.id)
    j2 = await make_job(db_session, sess1.id, user.id, agent.id)
    await make_job(db_session, sess2.id, user.id, agent.id)

    results = await JobRepository(db_session).get_by_session(sess1.id)
    ids = {r.id for r in results}
    assert j1.id in ids
    assert j2.id in ids
    assert len(results) == 2


async def test_get_by_session_empty(db_session: AsyncSession) -> None:
    results = await JobRepository(db_session).get_by_session(uuid.uuid4())
    assert results == []


# ── get_by_buyer ──────────────────────────────────────────────────────────────


async def test_get_by_buyer_returns_correct_jobs(db_session: AsyncSession) -> None:
    buyer1 = await make_user(db_session)
    buyer2 = await make_user(db_session)
    agent = await make_agent(db_session, buyer1.id)
    sess1 = await make_session(db_session, buyer1.id)
    sess2 = await make_session(db_session, buyer2.id)

    j1 = await make_job(db_session, sess1.id, buyer1.id, agent.id)
    j2 = await make_job(db_session, sess1.id, buyer1.id, agent.id)
    await make_job(db_session, sess2.id, buyer2.id, agent.id)

    results = await JobRepository(db_session).get_by_buyer(buyer1.id)
    ids = {r.id for r in results}
    assert j1.id in ids
    assert j2.id in ids
    assert len(results) == 2


async def test_get_by_buyer_empty(db_session: AsyncSession) -> None:
    results = await JobRepository(db_session).get_by_buyer(uuid.uuid4())
    assert results == []
