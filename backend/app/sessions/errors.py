"""Errors the session layer raises; `code` is what the protocol's ERROR carries."""

from __future__ import annotations


class SessionError(Exception):
    """A session or job request was refused."""

    code = "session_error"
    http_status = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidPhaseError(SessionError):
    """The command isn't valid in the session's phase or the job's status (GAP-ORC-06)."""

    code = "INVALID_PHASE"
    http_status = 409


class NotFoundError(SessionError):
    """The session, job or agent doesn't exist (or isn't the caller's)."""

    code = "not_found_error"
    http_status = 404


class AgentUnavailableError(SessionError):
    """The agent isn't ACTIVE, or failed its health check or handshake."""

    code = "agent_unavailable"
    http_status = 409


class ForbiddenError(SessionError):
    """The caller may not act on this session or job."""

    code = "forbidden"
    http_status = 403
