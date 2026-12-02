from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models.jobs import Job
from app.repositories.base import BaseRepository


class JobRepository(BaseRepository[Job]):
    model = Job

    # Jobs are created and moved only through app.sessions (SessionService.start_job,
    # JobService), which guard every transition; this repository only reads.

    async def get_by_session(self, session_id: uuid.UUID) -> list[Job]:
        result = await self.session.execute(select(Job).where(Job.session_id == session_id))
        return list(result.scalars().all())

    async def get_by_buyer(self, buyer_id: uuid.UUID) -> list[Job]:
        result = await self.session.execute(select(Job).where(Job.buyer_id == buyer_id))
        return list(result.scalars().all())
