"""Onboarding checks for service agents.

Onboarding is register-then-verify:

1. `precheck(base_url)`, before submission: key-less, GET /health only.
2. The owner registers the listing (DRAFT) and receives the orchestrator key,
   then sets it in the agent as ORCHESTRATOR_API_KEY.
3. `verify(base_url, key)`: health, then capabilities with the key, then a
   POST /connect dry run whose WebSocket dial-back must arrive. Only a verified
   agent moves to PENDING (admin review).

Each step runs only if the previous one passed, through one `AgentProbeClient`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.services.agent_probe import AgentProbeClient, ConnectCheckResult
from app.services.capabilities import CapabilitiesError, parse_capabilities
from app.services.health_client import HealthCheckResult


class AgentValidationError(Exception):
    """Raised when a service agent does not satisfy onboarding checks."""


@dataclass(frozen=True)
class AgentPrecheckResult:
    """Outcome of the key-less pre-submission check."""

    base_url: str
    health: HealthCheckResult


@dataclass(frozen=True)
class AgentVerificationResult:
    """Outcome of the full check with the listing's orchestrator key."""

    base_url: str
    health: HealthCheckResult
    capabilities: dict[str, Any]
    connect: ConnectCheckResult


def normalize_base_url(base_url: str) -> str:
    """The base URL without a trailing slash, as stored and probed."""
    return base_url.rstrip("/")


_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]", "0.0.0.0")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def equivalent_base_urls(base_url: str) -> list[str]:
    """Lower-cased spellings of the same endpoint, for the duplicate-listing check: any
    case of scheme and host, with or without the default port, and every loopback alias
    (`localhost:7002` and `127.0.0.1:7002` are one agent)."""
    parts = urlsplit(normalize_base_url(base_url).lower())
    scheme = parts.scheme
    host = parts.hostname or ""
    host = f"[{host}]" if ":" in host else host
    path = parts.path.rstrip("/")
    try:
        port = parts.port
    except ValueError:
        port = None
    default = _DEFAULT_PORTS.get(scheme)
    hosts = _LOOPBACK_HOSTS if host in _LOOPBACK_HOSTS else (host,)
    ports: tuple[int | None, ...] = (None, default) if port in (None, default) else (port,)
    return sorted(
        {f"{scheme}://{h if p is None else f'{h}:{p}'}{path}" for h in hosts for p in ports}
    )


class AgentValidator:
    """Runs the onboarding checks: `precheck` before submission, `verify` with the key."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        dial_back_timeout_seconds: float = 10.0,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.dial_back_timeout_seconds = dial_back_timeout_seconds

    def _probe(self, base_url: str, orchestrator_key: str | None) -> AgentProbeClient:
        return AgentProbeClient(
            base_url,
            orchestrator_key=orchestrator_key,
            timeout_seconds=self.timeout_seconds,
            dial_back_timeout_seconds=self.dial_back_timeout_seconds,
        )

    async def precheck(self, base_url: str) -> AgentPrecheckResult:
        """Key-less pre-submission check: the agent is up and ready."""
        normalized = normalize_base_url(base_url)
        async with self._probe(normalized, None) as probe:
            health = self._require_healthy(await probe.check_health())
        return AgentPrecheckResult(base_url=normalized, health=health)

    async def fetch_capabilities(self, base_url: str, orchestrator_key: str) -> dict[str, Any]:
        """GET /capabilities with the listing's key (the actions refresh, FE-22)."""
        async with self._probe(normalize_base_url(base_url), orchestrator_key) as probe:
            result = await probe.fetch_capabilities()
        if not result.ok or result.capabilities is None:
            raise AgentValidationError(result.reason or "GET /capabilities failed.")
        return result.capabilities

    async def verify(self, base_url: str, orchestrator_key: str) -> AgentVerificationResult:
        """Full check with the listing's orchestrator key, as the runtime talks to the agent."""
        normalized = normalize_base_url(base_url)
        async with self._probe(normalized, orchestrator_key) as probe:
            health = self._require_healthy(await probe.check_health())

            capabilities = await probe.fetch_capabilities()
            if not capabilities.ok or capabilities.capabilities is None:
                raise AgentValidationError(capabilities.reason or "GET /capabilities failed.")
            try:
                parse_capabilities(capabilities.capabilities)
            except CapabilitiesError as exc:
                raise AgentValidationError(str(exc)) from exc

            connect = await probe.check_connect()
            if not connect.ok:
                raise AgentValidationError(connect.reason or "POST /connect failed.")

        return AgentVerificationResult(
            base_url=normalized,
            health=health,
            capabilities=capabilities.capabilities,
            connect=connect,
        )

    @staticmethod
    def _require_healthy(result: HealthCheckResult) -> HealthCheckResult:
        if not result.healthy:
            raise AgentValidationError(
                f"GET /health failed: {result.reason or result.status}. "
                "The agent must respond to GET /health within 3 seconds with "
                '{"status": "ok"|"degraded", "ready": true}.'
            )
        if not result.ready:
            raise AgentValidationError(
                "GET /health returned ready=false. "
                "The agent must report ready=true before it can be onboarded."
            )
        return result
