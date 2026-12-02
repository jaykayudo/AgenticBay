"""Onboarding probe for service agents (C4, GAP-AGT-04, GAP-SDK-01).

`AgentProbeClient` checks a service agent the same way the runtime talks to it:
GET /health, GET /capabilities with the orchestrator key, and a POST /connect dry
run whose WebSocket dial-back must reach `/ws/service/{probe session}`.

Probe sessions never touch the session store, jobs or users. They live only in
Redis for `PROBE_TTL_SECONDS`, so any web instance can accept the dial-back.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self

import httpx

from app.agents.orchestrator.schema import ServiceConnectRequest
from app.agents.signing import signed_headers
from app.auth.ws_tokens import PROBE_SUBJECT, create_service_ws_token
from app.core.config import settings
from app.core.redis import get_redis
from app.services.health_client import AgentHealthClient, HealthCheckResult

PROBE_SESSION_PREFIX = "probe-"
PROBE_TTL_SECONDS = 60
_PROBE_KEY_PREFIX = "agent_probe"
_PROBE_DIALED_PREFIX = "agent_probe_dialed"
_DIAL_BACK_POLL_SECONDS = 0.2


@dataclass(frozen=True)
class CapabilitiesCheckResult:
    """Outcome of GET /capabilities."""

    ok: bool
    capabilities: dict[str, Any] | None
    reason: str | None
    status_code: int | None


@dataclass(frozen=True)
class ConnectCheckResult:
    """Outcome of the POST /connect dry run and the WebSocket dial-back."""

    ok: bool
    accepted: bool  # /connect answered 200
    dialed_back: bool  # the agent opened /ws/service/{session_id} with its token
    reason: str | None
    session_id: str
    dial_back_ms: float | None


# ── Probe session registry (Redis) ────────────────────────────────────────────


def is_probe_session(session_id: str) -> bool:
    """True for session ids minted by `AgentProbeClient.check_connect`."""
    return session_id.startswith(PROBE_SESSION_PREFIX)


async def register_probe_session(session_id: str) -> None:
    """Allow one dial-back for `session_id` (its single-use token proves the caller)."""
    redis = await get_redis()
    await redis.set(f"{_PROBE_KEY_PREFIX}:{session_id}", "1", ex=PROBE_TTL_SECONDS)


async def record_probe_dial_back(session_id: str) -> bool:
    """Called by the service WebSocket route after the token checked out. True if live."""
    redis = await get_redis()
    if not await redis.exists(f"{_PROBE_KEY_PREFIX}:{session_id}"):
        return False
    await redis.set(f"{_PROBE_DIALED_PREFIX}:{session_id}", "1", ex=PROBE_TTL_SECONDS)
    return True


async def _probe_dialed_back(session_id: str) -> bool:
    redis = await get_redis()
    return bool(await redis.exists(f"{_PROBE_DIALED_PREFIX}:{session_id}"))


async def _clear_probe_session(session_id: str) -> None:
    redis = await get_redis()
    await redis.delete(f"{_PROBE_KEY_PREFIX}:{session_id}", f"{_PROBE_DIALED_PREFIX}:{session_id}")


# ── Client ────────────────────────────────────────────────────────────────────


class AgentProbeClient:
    """One shared HTTP client per validation run. Use as `async with`."""

    def __init__(
        self,
        base_url: str,
        *,
        orchestrator_key: str | None = None,
        timeout_seconds: float = 10.0,
        dial_back_timeout_seconds: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.orchestrator_key = orchestrator_key
        self.timeout_seconds = timeout_seconds
        self.dial_back_timeout_seconds = dial_back_timeout_seconds
        self._client = http_client
        self._owns_client = http_client is None
        self._health_client = AgentHealthClient()

    async def __aenter__(self) -> Self:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=True)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        """The shared HTTP client; only available inside `async with`."""
        if self._client is None:
            raise RuntimeError("AgentProbeClient must be used as an async context manager")
        return self._client

    def _key_headers(self) -> dict[str, str]:
        return {"X-Orchestrator-Key": self.orchestrator_key} if self.orchestrator_key else {}

    async def check_health(self) -> HealthCheckResult:
        """GET /health with the runtime's rules (3-second timeout, status and ready)."""
        return await self._health_client.check(self.base_url, client=self.client)

    async def fetch_capabilities(self) -> CapabilitiesCheckResult:
        """GET /capabilities, sending the orchestrator key as the runtime does."""
        url = f"{self.base_url}/capabilities"
        try:
            response = await self.client.get(url, headers=self._key_headers())
        except httpx.TimeoutException:
            return CapabilitiesCheckResult(False, None, f"GET {url} timed out.", None)
        except httpx.HTTPError as exc:
            return CapabilitiesCheckResult(False, None, f"GET {url} failed: {exc}", None)

        if response.status_code in (401, 403):
            return CapabilitiesCheckResult(
                False,
                None,
                f"GET {url} returned HTTP {response.status_code}: the agent rejected the "
                "orchestrator key. Set ORCHESTRATOR_API_KEY in the agent to the key shown "
                "for this listing.",
                response.status_code,
            )
        if response.status_code != 200:
            return CapabilitiesCheckResult(
                False,
                None,
                f"GET {url} returned HTTP {response.status_code}.",
                response.status_code,
            )
        try:
            payload = response.json()
        except ValueError:
            return CapabilitiesCheckResult(
                False, None, f"GET {url} did not return valid JSON.", response.status_code
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("message"), str):
            return CapabilitiesCheckResult(
                False,
                None,
                'GET /capabilities must return {"message": "<string>"}.',
                response.status_code,
            )
        return CapabilitiesCheckResult(True, payload, None, response.status_code)

    async def check_connect(self) -> ConnectCheckResult:
        """POST /connect for a throwaway probe session and wait for the WebSocket dial-back."""
        if not self.orchestrator_key:
            raise ValueError("check_connect needs the agent's orchestrator key")

        session_id = f"{PROBE_SESSION_PREFIX}{uuid.uuid4()}"
        await register_probe_session(session_id)
        try:
            return await self._connect_and_wait(session_id)
        finally:
            await _clear_probe_session(session_id)

    async def _connect_and_wait(self, session_id: str) -> ConnectCheckResult:
        url = f"{self.base_url}/connect"
        assert self.orchestrator_key is not None
        token = await create_service_ws_token(agent_id=PROBE_SUBJECT, session_id=session_id)
        body = ServiceConnectRequest(
            session_id=session_id,
            token=token,
            orchestrator_ws_url=settings.ORCHESTRATOR_WS_URL,
            ws_url=f"{settings.ORCHESTRATOR_WS_URL.rstrip('/')}/ws/service/{session_id}"
            f"?token={token}",
            probe=True,
        )
        raw_body = body.model_dump_json().encode()

        def failed(reason: str, *, accepted: bool = False) -> ConnectCheckResult:
            return ConnectCheckResult(False, accepted, False, reason, session_id, None)

        try:
            response = await self.client.post(
                url,
                content=raw_body,
                headers={
                    "Content-Type": "application/json",
                    **self._key_headers(),
                    **signed_headers(self.orchestrator_key, raw_body),
                },
            )
        except httpx.TimeoutException:
            return failed(f"POST {url} timed out.")
        except httpx.HTTPError as exc:
            return failed(f"POST {url} failed: {exc}")
        if response.status_code in (401, 403):
            return failed(
                f"POST {url} returned HTTP {response.status_code}: the agent rejected the "
                "orchestrator key."
            )
        if response.status_code != 200:
            return failed(f"POST {url} returned HTTP {response.status_code}.")

        start = time.monotonic()
        deadline = start + self.dial_back_timeout_seconds
        while time.monotonic() < deadline:
            if await _probe_dialed_back(session_id):
                elapsed = (time.monotonic() - start) * 1000
                return ConnectCheckResult(True, True, True, None, session_id, elapsed)
            await asyncio.sleep(_DIAL_BACK_POLL_SECONDS)

        return failed(
            f"POST {url} succeeded, but the agent did not open "
            f"{settings.ORCHESTRATOR_WS_URL}/ws/service/{session_id} within "
            f"{self.dial_back_timeout_seconds:.0f} seconds. Check that the agent can reach "
            "ORCHESTRATOR_WS_URL and opens the ws_url from the /connect body.",
            accepted=True,
        )
