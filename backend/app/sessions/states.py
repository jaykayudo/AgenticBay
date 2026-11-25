"""State machines and command gating for sessions and jobs (D-25, D-23, D-52).

Every status change goes through `app.core.transitions.transition` with these
machines, so two concurrent attempts produce exactly one change.
"""

from __future__ import annotations

from app.core.transitions import StateMachine
from app.models.jobs import JobStatus
from app.models.sessions import SessionPhase

SESSION_MACHINE: StateMachine[SessionPhase] = StateMachine(
    "session",
    {
        SessionPhase.STARTED: {SessionPhase.CONNECTED, SessionPhase.CLOSED},
        SessionPhase.CONNECTED: {SessionPhase.IN_JOB, SessionPhase.CLOSED, SessionPhase.STARTED},
        SessionPhase.IN_JOB: {SessionPhase.CONNECTED, SessionPhase.CLOSED},
    },
)

J = JobStatus
JOB_MACHINE: StateMachine[JobStatus] = StateMachine(
    "job",
    {
        J.CREATED: {J.AWAITING_PAYMENT, J.IN_PROGRESS, J.DELIVERED, J.CANCELLED, J.FAILED},
        J.AWAITING_PAYMENT: {J.IN_PROGRESS, J.EXPIRED, J.CANCELLED},
        J.IN_PROGRESS: {J.DELIVERED, J.FAILED, J.CANCELLED},
        J.DELIVERED: {J.ACCEPTED, J.DISPUTED},
        J.DISPUTED: {J.ACCEPTED, J.RESOLVED},
        J.ACCEPTED: {J.SETTLED},
    },
)

# A job in one of these no longer blocks its session: the next job may start and
# the session may close. DISPUTED is here because the dispute runs on its own
# (admins resolve it, Phase 9); it must not hold the chat open for days.
JOB_DONE_FOR_SESSION: frozenset[JobStatus] = frozenset(
    {J.ACCEPTED, J.SETTLED, J.EXPIRED, J.CANCELLED, J.FAILED, J.DISPUTED, J.RESOLVED}
)
JOB_OPEN: frozenset[JobStatus] = frozenset(set(JobStatus) - JOB_DONE_FOR_SESSION)

# Statuses a user may cancel from (D-52: never once delivered).
JOB_CANCELLABLE: frozenset[JobStatus] = frozenset({J.CREATED, J.AWAITING_PAYMENT, J.IN_PROGRESS})

# Commands from the user agent each session phase accepts (GAP-ORC-06). Anything
# else is answered with INVALID_PHASE. Job commands are also checked against the
# job's own status (JOB_COMMAND_STATUSES).
PHASE_COMMANDS: dict[SessionPhase, frozenset[str]] = {
    SessionPhase.STARTED: frozenset({"SEARCH_AGENT", "CONNECT_AGENT", "CLOSE"}),
    SessionPhase.CONNECTED: frozenset({"SERVICE_AGENT", "CLOSE"}),
    SessionPhase.IN_JOB: frozenset(
        {"SERVICE_AGENT", "PAYMENT_SUCCESSFUL", "ACCEPT", "DISPUTE", "CANCEL"}
    ),
    SessionPhase.CLOSED: frozenset(),
}

JOB_COMMAND_STATUSES: dict[str, frozenset[JobStatus]] = {
    # Follow-up commands to the agent while it works on the open job
    "SERVICE_AGENT": frozenset({J.CREATED, J.IN_PROGRESS}),
    "PAYMENT_SUCCESSFUL": frozenset({J.AWAITING_PAYMENT}),
    "ACCEPT": frozenset({J.DELIVERED}),
    "DISPUTE": frozenset({J.DELIVERED}),
    "CANCEL": JOB_CANCELLABLE,
}


def command_allowed(phase: SessionPhase, command: str) -> bool:
    """Whether the session phase accepts `command` at all."""
    return command in PHASE_COMMANDS.get(phase, frozenset())
