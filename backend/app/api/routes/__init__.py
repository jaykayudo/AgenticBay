from app.api.routes.admin import router as admin_router
from app.api.routes.admin_admins import router as admin_admins_router
from app.api.routes.admin_auth import router as admin_auth_router
from app.api.routes.admin_market import router as admin_market_router
from app.api.routes.admin_payments import router as admin_payments_router
from app.api.routes.admin_sessions import router as admin_sessions_router
from app.api.routes.admin_settings import router as admin_settings_router
from app.api.routes.admin_settlement import router as admin_settlement_router
from app.api.routes.admin_transfers import router as admin_transfers_router
from app.api.routes.admin_wallets import router as admin_wallets_router
from app.api.routes.agent_sessions import router as agent_sessions_router
from app.api.routes.agents import router as agents_router
from app.api.routes.analytics import router as analytics_router
from app.api.routes.api_keys import router as api_keys_router
from app.api.routes.auth import router as auth_router
from app.api.routes.chains import router as chains_router
from app.api.routes.health import router as health_router
from app.api.routes.invoices import router as invoices_router
from app.api.routes.market import router as market_router
from app.api.routes.marketplace import router as marketplace_router
from app.api.routes.me import router as me_router
from app.api.routes.newsletter import router as newsletter_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.owner import router as owner_router
from app.api.routes.reviews import router as reviews_router
from app.api.routes.sessions import router as sessions_router
from app.api.routes.wallet import router as wallet_router
from app.api.routes.webhooks import router as webhooks_router

__all__ = [
    "admin_admins_router",
    "admin_auth_router",
    "admin_router",
    "admin_market_router",
    "admin_payments_router",
    "admin_sessions_router",
    "admin_settings_router",
    "admin_settlement_router",
    "admin_transfers_router",
    "admin_wallets_router",
    "agent_sessions_router",
    "agents_router",
    "api_keys_router",
    "auth_router",
    "chains_router",
    "health_router",
    "invoices_router",
    "market_router",
    "marketplace_router",
    "newsletter_router",
    "me_router",
    "owner_router",
    "analytics_router",
    "notifications_router",
    "reviews_router",
    "sessions_router",
    "wallet_router",
    "webhooks_router",
]
