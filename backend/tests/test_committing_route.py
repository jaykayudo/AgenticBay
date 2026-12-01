"""CommittingRoute: the request's session commits before the response goes out."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, FastAPI
from starlette.requests import HTTPConnection

from app.api.routing import CommittingRoute

events: list[str] = []


class FakeSession:
    def __init__(self) -> None:
        self.pending = True

    def in_transaction(self) -> bool:
        return self.pending

    async def commit(self) -> None:
        events.append("commit")
        self.pending = False


async def fake_db(connection: HTTPConnection) -> AsyncIterator[FakeSession]:
    session = FakeSession()
    connection.state.db_session = session
    yield session
    if session.pending:  # what get_db does after the response (request scope)
        events.append("late commit")


router = APIRouter(route_class=CommittingRoute)


@router.post("/write")
async def write(db: FakeSession = Depends(fake_db)) -> dict[str, bool]:
    events.append("handler")
    return {"ok": True}


app = FastAPI()
app.include_router(router)


async def test_the_session_commits_before_the_response_starts() -> None:
    events.clear()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            events.append("response")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/write",
        "raw_path": b"/write",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("test", 1),
        "server": ("test", 80),
    }
    await app(scope, receive, send)

    assert events == ["handler", "commit", "response"], "committed before answering, once"
