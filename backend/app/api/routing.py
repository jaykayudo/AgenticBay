"""Routes that commit the request's database session before the response is sent.

FastAPI closes request-scoped dependencies (and so commits `get_db`'s session) only
after the response has gone out. A client that writes and then reads at once (the
console approves an agent, then reloads the queue) could read before the commit
lands. `CommittingRoute` commits the session as soon as the handler has built its
response; `get_db`'s own commit afterwards finds nothing left to do.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

SESSION_STATE = "db_session"


class CommittingRoute(APIRoute):
    """An APIRoute that commits the request's session before answering."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            response = await handler(request)
            session: AsyncSession | None = getattr(request.state, SESSION_STATE, None)
            if session is not None and session.in_transaction():
                await session.commit()
            return response

        return route_handler


__all__ = ["SESSION_STATE", "CommittingRoute"]
