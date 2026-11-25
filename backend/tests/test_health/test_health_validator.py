"""
Tests for /health check validation during agent onboarding.
Covers: healthy, degraded, unhealthy, timeout, connection refused, non-JSON, invalid status.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.agent_probe import CapabilitiesCheckResult, ConnectCheckResult
from app.services.agent_validator import AgentValidationError, AgentValidator
from app.services.health_client import AgentHealthClient, HealthCheckResult

# ── HealthCheckResult helpers ─────────────────────────────────────────────────


def _mock_response(
    status_code: int = 200, body: dict | None = None, text: str | None = None
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    if body is not None:
        resp.json.return_value = body
    elif text is not None:
        resp.json.side_effect = ValueError("not JSON")
    return resp


# ── AgentHealthClient unit tests ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_health_client_ok_response() -> None:
    body = {"status": "ok", "ready": True, "version": "1.2.3", "active_sessions": 2}
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(200, body))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is True
    assert result.ready is True
    assert result.status == "ok"
    assert result.agent_version == "1.2.3"
    assert result.active_sessions == 2
    assert result.reason is None


@pytest.mark.asyncio
async def test_health_client_degraded_response() -> None:
    body = {"status": "degraded", "ready": True, "reason": "LLM provider slow"}
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(200, body))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is True  # degraded is still "healthy" (known status)
    assert result.ready is True
    assert result.status == "degraded"
    assert result.reason == "LLM provider slow"


@pytest.mark.asyncio
async def test_health_client_ready_false() -> None:
    body = {"status": "ok", "ready": False, "reason": "warming up"}
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(200, body))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is True
    assert result.ready is False


@pytest.mark.asyncio
async def test_health_client_non_200_status() -> None:
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(503))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is False
    assert result.ready is False
    assert result.status == "unreachable"
    assert "503" in (result.reason or "")


@pytest.mark.asyncio
async def test_health_client_timeout() -> None:
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is False
    assert result.status == "unreachable"
    assert "timed out" in (result.reason or "").lower() or "3 second" in (result.reason or "")


@pytest.mark.asyncio
async def test_health_client_connection_refused() -> None:
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("connection refused"))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is False
    assert result.status == "unreachable"
    assert result.reason is not None


@pytest.mark.asyncio
async def test_health_client_non_json_response() -> None:
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(200, text="not json"))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is False
    assert "JSON" in (result.reason or "")


@pytest.mark.asyncio
async def test_health_client_invalid_status_value() -> None:
    body = {"status": "flying", "ready": True}
    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=_mock_response(200, body))

        result = await AgentHealthClient().check("http://agent.local")

    assert result.healthy is False
    assert "flying" in (result.reason or "")


# ── AgentValidator tests ──────────────────────────────────────────────────────


def _health(*, healthy: bool = True, ready: bool = True, reason: str | None = None):
    return HealthCheckResult(
        healthy=healthy,
        ready=ready,
        status="ok" if healthy else "unreachable",
        reason=reason,
        agent_version="2.0.0" if healthy else None,
        active_sessions=1 if healthy else None,
        response_time_ms=42.0,
    )


CAPABILITIES = {
    "schema_version": 2,
    "message": "I can summarize documents.",
    "actions": [
        {
            "command": "summarize",
            "description": "Summarize a document",
            "pricing": {"model": "FIXED", "amount": "0.5", "token": "USDC"},
            "accepted_payment": [{"chain": "ARC", "token": "USDC"}],
        }
    ],
}


class _FakeProbe:
    """Stands in for AgentProbeClient; records which checks ran."""

    def __init__(self, health, capabilities=None, connect=None) -> None:
        self.health = health
        self.capabilities = capabilities or CapabilitiesCheckResult(True, CAPABILITIES, None, 200)
        self.connect = connect or ConnectCheckResult(True, True, True, None, "probe-1", 12.0)
        self.calls: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def check_health(self):
        self.calls.append("health")
        return self.health

    async def fetch_capabilities(self):
        self.calls.append("capabilities")
        return self.capabilities

    async def check_connect(self):
        self.calls.append("connect")
        return self.connect


def _validator_with(probe: _FakeProbe) -> AgentValidator:
    validator = AgentValidator()
    validator._probe = lambda base_url, key: probe  # type: ignore[method-assign]
    return validator


@pytest.mark.asyncio
async def test_verify_fails_fast_on_unhealthy_agent() -> None:
    probe = _FakeProbe(_health(healthy=False, ready=False, reason="Connection refused"))

    with pytest.raises(AgentValidationError, match="health"):
        await _validator_with(probe).verify("http://agent.local", "key")

    assert probe.calls == ["health"]


@pytest.mark.asyncio
async def test_verify_fails_on_ready_false() -> None:
    probe = _FakeProbe(_health(ready=False))

    with pytest.raises(AgentValidationError, match="ready=false"):
        await _validator_with(probe).verify("http://agent.local", "key")


@pytest.mark.asyncio
async def test_verify_stops_when_capabilities_rejects_the_key() -> None:
    probe = _FakeProbe(
        _health(),
        capabilities=CapabilitiesCheckResult(False, None, "rejected the orchestrator key", 401),
    )

    with pytest.raises(AgentValidationError, match="orchestrator key"):
        await _validator_with(probe).verify("http://agent.local", "key")

    assert probe.calls == ["health", "capabilities"]


@pytest.mark.asyncio
async def test_verify_fails_when_agent_does_not_dial_back() -> None:
    probe = _FakeProbe(
        _health(),
        connect=ConnectCheckResult(False, True, False, "did not open the WebSocket", "p", None),
    )

    with pytest.raises(AgentValidationError, match="WebSocket"):
        await _validator_with(probe).verify("http://agent.local", "key")


@pytest.mark.asyncio
async def test_verify_returns_health_capabilities_and_connect() -> None:
    probe = _FakeProbe(_health())

    result = await _validator_with(probe).verify("http://agent.local/", "key")

    assert probe.calls == ["health", "capabilities", "connect"]
    assert result.base_url == "http://agent.local"
    assert result.health.agent_version == "2.0.0"
    assert result.capabilities == CAPABILITIES
    assert result.connect.dialed_back is True


@pytest.mark.asyncio
async def test_precheck_only_checks_health() -> None:
    probe = _FakeProbe(_health())

    result = await _validator_with(probe).precheck("http://agent.local")

    assert probe.calls == ["health"]
    assert result.health.ready is True


@pytest.mark.asyncio
async def test_verify_refuses_capabilities_that_are_not_v2() -> None:
    probe = _FakeProbe(
        _health(),
        capabilities=CapabilitiesCheckResult(True, {"message": "old text"}, None, 200),
    )
    with pytest.raises(AgentValidationError, match="schema_version"):
        await _validator_with(probe).verify("http://agent.local", "key")
    assert probe.calls == ["health", "capabilities"]
