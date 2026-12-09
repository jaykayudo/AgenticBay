from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware

from .agentic_protocol import verify_connect
from .capabilities import CAPABILITIES
from .models import ServiceConnectRequest
from .orchestrator_ws import OrchestratorWSClient
from .session_manager import SessionManager

logger = logging.getLogger(__name__)

session_manager = SessionManager()
_startup_time: float = 0.0

VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    global _startup_time
    _startup_time = time.monotonic()
    logger.info("Crypto Market Agent starting")
    yield
    logger.info("Crypto Market Agent shutting down")


app = FastAPI(
    title="Crypto Market Agent",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _verify_orchestrator_key(key: str) -> None:
    from .config import settings

    if key != settings.ORCHESTRATOR_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid orchestrator key",
        )


@app.get("/capabilities")
async def capabilities(x_orchestrator_key: str = Header(...)) -> dict:
    _verify_orchestrator_key(x_orchestrator_key)
    return CAPABILITIES


@app.post("/connect", status_code=status.HTTP_200_OK)
async def connect(request: Request, x_orchestrator_key: str = Header(...)) -> dict:
    """The orchestrator hands us a session: verify its signature, then dial back."""
    from .config import settings

    _verify_orchestrator_key(x_orchestrator_key)
    body = await request.body()
    if not verify_connect(settings.ORCHESTRATOR_API_KEY, body, request.headers):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid connect signature"
        )
    payload = ServiceConnectRequest.model_validate_json(body)

    state = session_manager.create(payload.session_id)
    ws_client = OrchestratorWSClient(
        session_id=payload.session_id,
        ws_url=payload.ws_url
        or f"{payload.orchestrator_ws_url}/ws/service/{payload.session_id}?token={payload.token}",
        session_manager=session_manager,
        reconnect_url=payload.reconnect_url,
        agent_id=payload.agent_id,
        orchestrator_key=settings.ORCHESTRATOR_API_KEY,
    )
    state.orchestrator_ws = ws_client

    asyncio.create_task(ws_client.run())

    logger.info("Session %s created, dialling back to orchestrator", payload.session_id)
    return {"status": "connected"}


@app.get("/health")
async def health() -> dict:
    """
    Unauthenticated liveness endpoint. Must respond within 3 seconds.
    Returns at minimum: status ("ok"|"degraded"), ready (bool).
    """
    from .cmc import cmc
    from .config import settings

    active = session_manager.active_count
    uptime = int(time.monotonic() - _startup_time) if _startup_time else 0
    problems = []
    if not settings.ANTHROPIC_API_KEY:
        problems.append("ANTHROPIC_API_KEY is not configured")
    if not cmc.configured:
        problems.append("CMC_API_KEY is not configured (or set CMC_KEYLESS=true for development)")
    base = {
        "agent": "crypto-market",
        "version": VERSION,
        "uptime_seconds": uptime,
        "active_sessions": active,
    }
    if problems:
        return {"status": "degraded", "ready": False, **base, "reason": "; ".join(problems)}
    return {
        "status": "ok",
        "ready": True,
        **base,
        "dependencies": {
            "anthropic": "ok",
            "coinmarketcap": "keyless (development)" if cmc.keyless else "ok",
        },
    }
