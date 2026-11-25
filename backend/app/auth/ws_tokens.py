"""Tokens for the orchestrator's two session sockets (GAP-AUTH-01, GAP-AUTH-03).

- `user-ws`: an external user agent joins `/ws/user/{session}`; `sub` is the user.
- `service-ws`: a service agent dials back to `/ws/service/{session}`; `sub` is the
  agent. Valid five minutes and **single use**: its `jti` is stored in Redis when
  issued and consumed when the socket is accepted, so a leaked URL can't be replayed.

Each token names its audience, so a user token never opens a service socket.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from jose import ExpiredSignatureError, JWTError, jwt

from app.core.config import settings
from app.core.redis import get_redis

USER_WS_AUDIENCE = "user-ws"
SERVICE_WS_AUDIENCE = "service-ws"
WS_TOKEN_TTL_SECONDS = 300
_JTI_PREFIX = "ws_jti"
PROBE_SUBJECT = "probe"


class WsTokenError(Exception):
    """The token is missing, malformed, expired, for another socket, or already used."""


@dataclass(frozen=True)
class WsClaims:
    """The claims of an accepted socket token."""

    subject: str
    session_id: str
    job_id: str | None = None
    agent_id: str | None = None


def _encode(claims: dict[str, object]) -> str:
    token: str = jwt.encode(claims, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return token


def _base(audience: str, subject: str, session_id: uuid.UUID | str) -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "aud": audience,
        "sub": subject,
        "session_id": str(session_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=WS_TOKEN_TTL_SECONDS)).timestamp()),
    }


def create_user_ws_token(*, user_id: uuid.UUID | str, session_id: uuid.UUID | str) -> str:
    """Token for an external user agent's protocol socket."""
    return _encode(_base(USER_WS_AUDIENCE, str(user_id), session_id))


async def create_service_ws_token(
    *,
    agent_id: uuid.UUID | str,
    session_id: uuid.UUID | str,
    job_id: uuid.UUID | str | None = None,
) -> str:
    """Single-use token for a service agent's dial-back (`agent_id` "probe" for onboarding)."""
    claims = _base(SERVICE_WS_AUDIENCE, str(agent_id), session_id)
    jti = secrets.token_urlsafe(16)
    claims["jti"] = jti
    if job_id is not None:
        claims["job_id"] = str(job_id)
    await (await get_redis()).set(f"{_JTI_PREFIX}:{jti}", "1", ex=WS_TOKEN_TTL_SECONDS)
    return _encode(claims)


def _decode(token: str, audience: str) -> dict[str, object]:
    try:
        return dict(
            jwt.decode(
                token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM], audience=audience
            )
        )
    except ExpiredSignatureError as exc:
        raise WsTokenError("token expired") from exc
    except JWTError as exc:
        raise WsTokenError("invalid token") from exc


def verify_user_ws_token(token: str, session_id: str) -> WsClaims:
    """Claims of a `user-ws` token issued for `session_id`."""
    claims = _decode(token, USER_WS_AUDIENCE)
    if claims.get("session_id") != session_id:
        raise WsTokenError("token is for another session")
    return WsClaims(subject=str(claims["sub"]), session_id=session_id)


async def consume_service_ws_token(token: str, session_id: str) -> WsClaims:
    """Claims of a `service-ws` token for `session_id`, consuming its `jti` (single use)."""
    claims = _decode(token, SERVICE_WS_AUDIENCE)
    if claims.get("session_id") != session_id:
        raise WsTokenError("token is for another session")
    jti = claims.get("jti")
    if not isinstance(jti, str) or not await (await get_redis()).getdel(f"{_JTI_PREFIX}:{jti}"):
        raise WsTokenError("token already used")
    subject = str(claims["sub"])
    return WsClaims(
        subject=subject,
        session_id=session_id,
        job_id=str(claims["job_id"]) if claims.get("job_id") else None,
        agent_id=None if subject == PROBE_SUBJECT else subject,
    )
