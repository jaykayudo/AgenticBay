import json
import os
from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.modes import NetworkMode


def _env_files() -> tuple[str, ...]:
    """`.env`, then `.env.<ENV_MODE>` on top when ENV_MODE is set (e.g. `demo`).

    The shared file holds secrets; the mode file holds that mode's database,
    Redis index and NETWORK_MODE. Real environment variables override both.
    """
    mode = os.environ.get("ENV_MODE", "").strip().lower()
    return (".env", f".env.{mode}") if mode else (".env",)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_files(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Agentic Bay"
    APP_ENV: Literal["development", "staging", "production", "testing"] = "development"
    # Required: which networks this deployment uses. Must match deployment_meta (D-59).
    NETWORK_MODE: NetworkMode
    DEBUG: bool = False
    SECRET_KEY: str
    JWT_SECRET: str

    # Server
    HOST: str = "0.0.0.0"
    PORT: int = 8080

    # Database
    # Celery workers set this: no pooled connections survive a fork or cross event loops.
    DB_NULL_POOL: bool = False
    DATABASE_URL: str
    DATABASE_URL_SYNC: str

    @field_validator("DATABASE_URL", mode="after")
    @classmethod
    def normalize_asyncpg_url(cls, v: str) -> str:
        """Translate common libpq params to asyncpg-compatible params."""
        if not v.startswith("postgresql+asyncpg://"):
            return v

        parsed = urlsplit(v)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        sslmode = query.pop("sslmode", None)
        if sslmode and "ssl" not in query:
            query["ssl"] = sslmode
        return urlunsplit(parsed._replace(query=urlencode(query)))

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # CORS
    CORS_ORIGINS: list[str] = ["http://localhost:3000"]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            result: list[str] = json.loads(v)
            return result
        return list(v)

    # Secrets at rest (C-4): base64url 32-byte key for AES-256-GCM, one per mode.
    # Generate with `uv run python -m app.cli keys generate-master-key`.
    KEY_MASTER_KEY: str = ""

    # JWT
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_SECONDS: int = 60 * 60 * 24
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # OAuth sign-in
    # Google sign-in (Phase 12): an OAuth client of type "Web application" whose
    # authorized redirect URI is GOOGLE_REDIRECT_URI (default {FRONTEND_URL}/auth/callback)
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = ""
    # GitHub sign-in: an OAuth App whose authorization callback URL is GITHUB_REDIRECT_URI
    # (default {FRONTEND_URL}/auth/callback/github)
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_REDIRECT_URI: str = ""
    FACEBOOK_AUTH_URL: str | None = None

    # Beat schedule (D-27): how often each periodic task runs, in seconds
    TASK_INVOICES_EXPIRE_SECONDS: int = 60
    TASK_PAYMENTS_MATCH_SECONDS: int = 60
    TASK_INDEXERS_HEARTBEAT_SECONDS: int = 60
    TASK_SETTLEMENT_SECONDS: int = 15
    # Keep in step with the platform setting wallets.balance_poll_minutes (5)
    TASK_WALLETS_SYNC_SECONDS: int = 300
    TASK_REFUNDS_HOLDS_SECONDS: int = 900
    # Indexers (Phase 7): a heartbeat older than this raises an admin alert
    INDEXER_STALE_SECONDS: int = 120
    INDEXER_SIM_POLL_SECONDS: float = 1.0
    INDEXER_SIM_SWEEP_SECONDS: float = 5.0
    # Real chains (Phase 11): Horizon is polled per watched account; Circle is swept
    # (its webhook is the stream)
    INDEXER_STELLAR_POLL_SECONDS: float = 5.0
    INDEXER_STELLAR_SWEEP_SECONDS: float = 120.0
    INDEXER_CIRCLE_SWEEP_SECONDS: float = 60.0
    TASK_ESCROW_COOLDOWN_SECONDS: int = 900
    TASK_SIM_CONFIRM_SECONDS: int = 5
    TASK_AGENTS_HEALTH_SECONDS: int = 42300
    TASK_AGENTS_STATS_SECONDS: int = 300
    # Session and job timers (Phase 5)
    TASK_JOBS_AUTO_ACCEPT_SECONDS: int = 60
    TASK_JOBS_DEADLINES_SECONDS: int = 300
    TASK_JOBS_CANCEL_TIMEOUTS_SECONDS: int = 30
    TASK_JOBS_ACCEPT_REMINDERS_SECONDS: int = 900
    TASK_SESSIONS_AUTO_CLOSE_SECONDS: int = 900

    # Transactional outbox: dispatch right after a commit that wrote events (tests turn it
    # off), plus a beat sweep every OUTBOX_SWEEP_SECONDS for retries and anything missed.
    OUTBOX_DISPATCH_ON_COMMIT: bool = True
    OUTBOX_SWEEP_SECONDS: int = 15

    # Platform settings (D-46): how long a value stays in the Redis cache after a read
    PLATFORM_SETTINGS_CACHE_SECONDS: int = 300

    # Marketplace search: Redis cache for categories, featured agents and stats
    SEARCH_CACHE_TTL_SECONDS: int = 300

    # API keys
    API_KEY_MAX_ACTIVE: int = 5
    API_KEY_MAX_PER_DAY: int = 10
    # How long a validated key lookup stays cached in Redis
    API_KEY_CACHE_TTL_SECONDS: int = 60
    # Read-side aggregates (marketplace and agent stats, analytics, admin totals) are
    # cached in Redis this long (D-56); 0 turns the cache off.
    AGGREGATE_CACHE_TTL_SECONDS: int = 1200
    # Show the demo seed's listings (the `.agents.example` agents) in the marketplace and
    # stats, labelled `demo: true` (D-34). False: live listings only.
    USE_DEMO_DATA: bool = True

    # Admin sign-in (D-30): its own JWT secret (required, at least 32 characters, different
    # from SECRET_KEY and JWT_SECRET), short sessions, TOTP and step-up.
    ADMIN_JWT_SECRET: str = ""
    ADMIN_ACCESS_TOKEN_SECONDS: int = 900
    ADMIN_REFRESH_TOKEN_SECONDS: int = 8 * 60 * 60
    ADMIN_MFA_TOKEN_SECONDS: int = 300
    ADMIN_STEP_UP_SECONDS: int = 300
    ADMIN_LOGIN_MAX_FAILURES: int = 5
    ADMIN_LOCKOUT_SECONDS: int = 900
    # The admin access cookie (read only by /admin/auth/verify for the Flower proxy)
    ADMIN_COOKIE_SECURE: bool = True
    # Market data (Phase 20, D-124): the USD price oracle for alerts, reports and display;
    # prices never move money (D-125). cmc: the Pro API with CMC_API_KEY; cmc_keyless: the
    # public API, LOCAL only (development and verification); fixed: MARKET_FIXED_PRICES
    # (tests, DEMO without a key); off: no prices anywhere.
    MARKET_DATA_PROVIDER: Literal["cmc", "cmc_keyless", "fixed", "off"] = "cmc"
    CMC_API_KEY: str = ""
    CMC_BASE_URL: str = "https://pro-api.coinmarketcap.com"
    MARKET_REFRESH_SECONDS: int = 300
    # Older quotes are "price unavailable" (P-4)
    MARKET_STALE_SECONDS: int = 900
    MARKET_FIXED_PRICES: dict[str, str] = {"USDC": "1", "XLM": "0.12", "SOL": "60"}

    # Flower (Celery monitoring). FLOWER_BASIC_AUTH ("user:password") lets backend/start run
    # it on FLOWER_PORT; FLOWER_URL is where the console's "Open Flower" link points
    # (empty: no link). Behind the nginx proxy (D-55) that's "/admin/flower/"; with
    # backend/start, "http://localhost:5555/admin/flower/".
    FLOWER_BASIC_AUTH: str = ""
    FLOWER_PORT: int = 5555
    FLOWER_URL: str = ""

    # Email + password sign-in (D-29)
    PASSWORD_MIN_LENGTH: int = 10
    # Failed logins per email before the account is locked, and for how long
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_LOCKOUT_SECONDS: int = 900
    # Login attempts allowed per IP per window, across all emails
    LOGIN_IP_MAX_ATTEMPTS: int = 30
    LOGIN_IP_WINDOW_SECONDS: int = 900
    PASSWORD_RESET_EXPIRE_SECONDS: int = 1800
    # Reject passwords found in breaches (HIBP k-anonymity range API; fails open)
    PASSWORD_BREACH_CHECK_ENABLED: bool = True

    # Email OTP auth
    EMAIL_OTP_EXPIRE_SECONDS: int = 60 * 10
    EMAIL_OTP_MAX_ATTEMPTS: int = 5
    EMAIL_OTP_RATE_LIMIT_WINDOW_SECONDS: int = 60 * 15
    EMAIL_OTP_RATE_LIMIT_MAX_REQUESTS: int = 3
    # true: print emails to stdout instead of sending them. Refused in MAINNET (Phase 2).
    # false: RESEND_API_KEY is required, or the process refuses to start.
    USE_CONSOLE_DELIVERY: bool = False
    RESEND_API_KEY: str = ""
    EMAIL_FROM_ADDRESS: str = "noreply@agentic.bay"

    # Public web app URL, used in email links (reset password, dashboard)
    FRONTEND_URL: str = "http://localhost:3000"
    # Web Push (D-32): generate with `uv run python -m app.cli notifications vapid-keys`.
    # Push is off while any of these is empty.
    VAPID_PUBLIC_KEY: str = ""
    VAPID_PRIVATE_KEY: str = ""
    VAPID_SUBJECT: str = ""  # mailto: or https: contact for push services
    # Seconds a notification socket keeps its user marked online (push is skipped meanwhile)
    PRESENCE_TTL_SECONDS: int = 60

    # Agent profile images — public base URL that uploaded images are served from
    AGENT_PROFILE_IMAGE_BASE_URL: str = "https://cdn.agenticbay.local/agents"

    # Orchestrator
    ORCHESTRATOR_WS_URL: str = "ws://localhost:8080"
    # How long an orchestrator job session stays in Redis
    ORCHESTRATOR_SESSION_TTL_SECONDS: int = 60 * 60 * 24

    # LLM provider for the orchestrator and the user agent: anthropic | ollama | deepseek
    LLM_PROVIDER: str = "anthropic"
    LLM_REQUEST_TIMEOUT_SECONDS: float = 120.0
    # Empty → the Anthropic SDK resolves credentials from the environment
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-sonnet-5-5"
    # low | medium | high | xhigh | max; empty to omit (needed for older models)
    ANTHROPIC_EFFORT: str = "low"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.1"
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-chat"

    # Chain layer (Phase 6). Comma-separated: ARC, SOLANA, STELLAR
    ENABLED_CHAINS: str = "ARC,SOLANA,STELLAR"
    # LOCAL now; AWS_KMS | GCP_KMS | VAULT before mainnet (D-58)
    KEY_MANAGER: str = "LOCAL"
    # Endpoints for TESTNET/MAINNET (checked against the mode at startup)
    ARC_RPC_URL: str = ""
    # A public Arc RPC the browser's wallet kit may use (never ARC_RPC_URL: it can hold a key)
    ARC_PUBLIC_RPC_URL: str = ""
    # Public endpoints the browser's wallet code may use (no keys): a Solana RPC for
    # building SPL transfers, a Horizon for Stellar payments (Phase 14, D-84)
    SOLANA_PUBLIC_RPC_URL: str = ""
    STELLAR_PUBLIC_HORIZON_URL: str = ""
    SOLANA_RPC_URL: str = ""
    STELLAR_HORIZON_URL: str = ""
    # LOCAL Stellar on the quickstart container instead of the simulator (Phase 11a):
    # set true, run the `stellar` compose profile, then `app.cli stellar bootstrap-local`
    # and put the issuer it prints in STELLAR_USDC_ISSUER. Horizon defaults to :8000.
    STELLAR_LOCAL_HORIZON: bool = False
    # USDC issuer on the LOCAL network (TESTNET and MAINNET use Circle's issuers)
    STELLAR_USDC_ISSUER: str = ""
    # Funds new accounts in LOCAL and TESTNET; empty in MAINNET (the GAS account does)
    STELLAR_FRIENDBOT_URL: str = ""
    # Base fee per operation, in stroops (fee bumps pay the same rate)
    STELLAR_BASE_FEE: int = 100
    # XLM the GAS account gives an account we open where there's no friendbot
    STELLAR_ACCOUNT_STARTING_BALANCE: str = "2"
    # USDC on Arc (ERC-20 interface of the native USDC; verify per network in Phase 11)
    ARC_USDC_ADDRESS: str = "0x3600000000000000000000000000000000000000"

    # Embeddings (D-28), configured apart from the LLM: voyage | ollama | openai.
    # Changing the model needs `uv run python -m app.cli reindex-embeddings`.
    EMBEDDING_PROVIDER: str = "voyage"
    EMBEDDING_MODEL: str = "voyage-3"
    # Only for models whose output size isn't known (app.llm.embeddings.KNOWN_DIMENSIONS)
    EMBEDDING_DIMENSION: int | None = None
    # Empty → the Voyage SDK reads VOYAGE_API_KEY from the process environment
    VOYAGE_API_KEY: str = ""
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"

    # Circle Wallets API
    CIRCLE_API_KEY: str = ""
    # One host for testnet and mainnet: the API key decides (TEST_API_KEY / LIVE_API_KEY)
    CIRCLE_BASE_URL: str = "https://api.circle.com"
    # 32-byte hex string — register once with Circle, never changes
    CIRCLE_ENTITY_SECRET: str = ""
    # RSA public key PEM used to encrypt entity secret ciphertext.
    # Fetch once from Circle (/v1/w3s/config/entity/publicKey) and store here.
    # If empty, CircleClient will fetch it automatically on first startup.
    CIRCLE_PUBLIC_KEY: str = ""
    CIRCLE_WALLET_SET_ID: str = ""

    # Marketplace treasury
    MARKETPLACE_WALLET_ADDRESS: str = ""
    MARKETPLACE_WALLET_ID: str = ""

    MARKETPLACE_FEE_PERCENT: float = 5.0
    BLOCKCHAIN: str = "ARC-TESTNET"

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
