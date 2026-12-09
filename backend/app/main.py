from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import (
    admin_admins_router,
    admin_auth_router,
    admin_market_router,
    admin_payments_router,
    admin_router,
    admin_sessions_router,
    admin_settings_router,
    admin_settlement_router,
    admin_transfers_router,
    admin_wallets_router,
    agent_sessions_router,
    agents_router,
    analytics_router,
    api_keys_router,
    auth_router,
    chains_router,
    health_router,
    invoices_router,
    market_router,
    marketplace_router,
    me_router,
    newsletter_router,
    notifications_router,
    owner_router,
    reviews_router,
    sessions_router,
    wallet_router,
    webhooks_router,
)
from app.api.routes.admin_console import router as admin_console_router
from app.api.routes.dev_sessions import router as dev_sessions_router
from app.api.routes.external import router as external_router
from app.core.config import settings
from app.core.database import close_asyncpg_pool
from app.core.redis import close_redis
from app.core.startup import run_startup_checks
from app.notifications.realtime import notification_hub
from app.payments.providers.simulated.routes import router as simulate_router
from app.payments.registry import simulation_enabled
from app.sessions.relay import session_relay
from app.websocket.orchestrator import router as ws_router
from app.websocket.user_agent_chat import router as user_agent_ws_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Email delivery (D-62) and the database's network mode (D-59) must check out first.
    await run_startup_checks()
    # No background work here: Celery workers and beat run it (D-27, `celery -A app.worker`).
    try:
        yield
    finally:
        await notification_hub.close()
        await session_relay.close()
        await close_redis()
        await close_asyncpg_pool()


app = FastAPI(
    title=settings.APP_NAME,
    openapi_url="/api/openapi.json" if not settings.is_production else None,
    docs_url="/api/docs" if not settings.is_production else None,
    redoc_url="/api/redoc" if not settings.is_production else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

app.include_router(auth_router, prefix="/api")
app.include_router(agents_router, prefix="/api")
app.include_router(api_keys_router, prefix="/api")
app.include_router(marketplace_router, prefix="/api")
app.include_router(market_router, prefix="/api")
app.include_router(admin_auth_router, prefix="/api")
app.include_router(admin_admins_router, prefix="/api")
app.include_router(admin_settings_router, prefix="/api")
app.include_router(admin_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(wallet_router, prefix="/api")
# Circle posts to /webhooks/circle (outside /api: not a client API)
app.include_router(webhooks_router)
app.include_router(sessions_router, prefix="/api")
app.include_router(agent_sessions_router, prefix="/api")
app.include_router(reviews_router, prefix="/api")
app.include_router(admin_sessions_router, prefix="/api")
app.include_router(admin_wallets_router, prefix="/api")
app.include_router(chains_router, prefix="/api")
app.include_router(invoices_router, prefix="/api")
app.include_router(admin_payments_router, prefix="/api")
app.include_router(admin_market_router, prefix="/api")
app.include_router(admin_transfers_router, prefix="/api")
app.include_router(admin_settlement_router, prefix="/api")
app.include_router(me_router, prefix="/api")
app.include_router(analytics_router, prefix="/api")
app.include_router(owner_router, prefix="/api")
app.include_router(newsletter_router, prefix="/api")
app.include_router(external_router)
app.include_router(admin_console_router, prefix="/api")


def include_dev_routes(application: FastAPI) -> None:
    """Dev routes for the simulated chain: LOCAL and DEMO only (404 elsewhere, D-59)."""
    if simulation_enabled():
        application.include_router(simulate_router, prefix="/api")
        application.include_router(dev_sessions_router, prefix="/api")


include_dev_routes(app)
app.include_router(health_router)
app.include_router(ws_router)
app.include_router(user_agent_ws_router)


@app.get("/", include_in_schema=False)
async def root() -> JSONResponse:
    return JSONResponse({"name": settings.APP_NAME, "status": "running"})
