"""The notification catalogue (D-32): every event, its category, channels and copy.

Email copy lives in `templates/email/<event>.{subject.txt,txt,html}`; the in-app
title and body are short Jinja strings here. Later phases add their events.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from app.models.notifications import NotificationType


class Category(enum.StrEnum):
    """Preference groups users switch channels on and off for."""

    PAYMENTS = "PAYMENTS"
    JOBS = "JOBS"
    ACCOUNT = "ACCOUNT"
    MARKETING = "MARKETING"


class Channel(enum.StrEnum):
    """Ways a notification reaches a user."""

    IN_APP = "in_app"
    EMAIL = "email"
    PUSH = "push"


@dataclass(frozen=True)
class EventSpec:
    """One notification event.

    `transactional` events are emails sent straight to an address (sign-in codes,
    reset links): no in-app row, no stored payload. `mandatory` events ignore the
    user's channel preferences (security notices). `high_priority` events are
    pushed even when the user has a live socket.
    """

    name: str
    category: Category
    channels: frozenset[Channel]
    notification_type: NotificationType | None = None
    inapp_title: str = ""
    inapp_body: str = ""
    transactional: bool = False
    mandatory: bool = False
    high_priority: bool = False


_IN_APP_EMAIL = frozenset({Channel.IN_APP, Channel.EMAIL})
_ALL = frozenset({Channel.IN_APP, Channel.EMAIL, Channel.PUSH})
_EMAIL_ONLY = frozenset({Channel.EMAIL})

_EVENTS = [
    # Transactional emails: carry a secret, go only to the given address.
    EventSpec("email_sign_in_code", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("email_verification", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("password_reset", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    # Account
    EventSpec(
        "welcome",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.WELCOME,
        inapp_title="Welcome to {{ app_name }}",
        inapp_body="Your account is ready. Browse the marketplace to hire your first agent.",
    ),
    EventSpec(
        "password_changed",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.ACCOUNT_SECURITY,
        inapp_title="Your password was changed",
        inapp_body="If this wasn't you, reset your password now and contact support.",
        mandatory=True,
    ),
    EventSpec(
        "api_key_created",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.API_KEY_CREATED,
        inapp_title="API key created",
        inapp_body="Key '{{ key_name }}' ({{ key_prefix }}…) was created.",
        mandatory=True,
    ),
    EventSpec(
        "api_key_revoked",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.API_KEY_REVOKED,
        inapp_title="API key revoked",
        inapp_body="Key '{{ key_name }}' ({{ key_prefix }}…) was revoked.",
        mandatory=True,
    ),
    EventSpec(
        "api_key_rotated",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.API_KEY_ROTATED,
        inapp_title="API key rotated",
        inapp_body="Key '{{ key_name }}' was replaced by a new key ({{ key_prefix }}…).",
        mandatory=True,
    ),
    # Agent owners
    EventSpec(
        "agent_listing_reviewed",
        Category.JOBS,
        _ALL,
        NotificationType.AGENT_LISTING_REVIEWED,
        inapp_title="{{ agent_name }} was {{ 'approved' if approved else 'rejected' }}",
        inapp_body=(
            "{% if approved %}{{ agent_name }} is now live in the marketplace."
            "{% else %}Reason: {{ reason }}{% endif %}"
        ),
    ),
    EventSpec(
        "agent_health_degraded",
        Category.JOBS,
        _ALL,
        NotificationType.AGENT_HEALTH_DEGRADED,
        inapp_title="Your agent failed a health check",
        inapp_body=(
            "{{ base_url }} failed its health check ({{ reason }}). It is suspended after "
            "{{ max_failures }} failures in a row."
        ),
    ),
    EventSpec(
        "agent_suspended",
        Category.JOBS,
        _ALL,
        NotificationType.AGENT_SUSPENDED,
        inapp_title="Your agent was suspended",
        inapp_body=(
            "{{ base_url }} failed {{ failure_count }} health checks in a row "
            "(last: {{ reason }}). Fix it and contact support to reactivate."
        ),
        high_priority=True,
    ),
    EventSpec(
        "agent_action_required",
        Category.JOBS,
        _ALL,
        NotificationType.AGENT_ACTION_REQUIRED,
        inapp_title="{{ agent_name }}: {{ action }}",
        inapp_body="{{ detail }}",
        high_priority=True,
    ),
    # Jobs and sessions (Phase 5)
    EventSpec(
        "job_delivered",
        Category.JOBS,
        _ALL,
        NotificationType.JOB_DELIVERED,
        inapp_title="{{ agent_name }} delivered job #{{ seq }}",
        inapp_body=(
            "Review the result and accept it or open a dispute. It is accepted "
            "automatically at {{ accept_deadline }}."
        ),
        high_priority=True,
    ),
    EventSpec(
        "acceptance_window_ending",
        Category.JOBS,
        _ALL,
        NotificationType.ACCEPTANCE_WINDOW_ENDING,
        inapp_title="Job #{{ seq }} is accepted automatically soon",
        inapp_body=(
            "{{ agent_name }}'s delivery is accepted at {{ accept_deadline }} unless you "
            "open a dispute before then."
        ),
        high_priority=True,
    ),
    EventSpec(
        "job_auto_accepted",
        Category.JOBS,
        _IN_APP_EMAIL,
        NotificationType.JOB_ACCEPTED,
        inapp_title="Job #{{ seq }} was accepted automatically",
        inapp_body="The acceptance window for {{ agent_name }}'s delivery ended without a dispute.",
    ),
    EventSpec(
        "job_cancelled",
        Category.JOBS,
        _IN_APP_EMAIL,
        NotificationType.JOB_CANCELLED,
        inapp_title="Job #{{ seq }} was cancelled",
        inapp_body="{{ reason_text }}",
    ),
    EventSpec(
        "job_failed",
        Category.JOBS,
        _ALL,
        NotificationType.JOB_FAILED,
        inapp_title="Job #{{ seq }} failed",
        inapp_body="{{ agent_name }} reported: {{ reason }}",
    ),
    EventSpec(
        "session_closed",
        Category.JOBS,
        frozenset({Channel.IN_APP}),
        NotificationType.SESSION_CLOSED,
        inapp_title="Your session with {{ agent_name or 'the marketplace' }} was closed",
        inapp_body="{{ reason_text }}",
    ),
    EventSpec(
        "dispute_opened",
        Category.JOBS,
        _ALL,
        NotificationType.DISPUTE_OPENED,
        inapp_title="A dispute was opened on {{ agent_name }}'s job",
        inapp_body=(
            "Reason: {{ reason }}. You can reply once with your side before an admin reviews it."
        ),
        high_priority=True,
    ),
    EventSpec(
        "review_received",
        Category.JOBS,
        _IN_APP_EMAIL,
        NotificationType.REVIEW_RECEIVED,
        inapp_title="{{ agent_name }} got a {{ rating }}-star review",
        inapp_body="{{ comment or 'No comment.' }}",
    ),
    # Admin alerts (AdminNotifier): email only, straight to admin addresses.
    EventSpec("admin_dispute_opened", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_dispute_reminder", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_outbox_failed", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    # Free text from an admin (OPS or SUPERADMIN), in-app only.
    EventSpec(
        "admin_message",
        Category.ACCOUNT,
        frozenset({Channel.IN_APP}),
        NotificationType.SYSTEM,
        inapp_title="{{ title }}",
        inapp_body="{{ body }}",
    ),
]

CATALOGUE: dict[str, EventSpec] = {spec.name: spec for spec in _EVENTS}


class UnknownEventError(KeyError):
    """No event with this name is in the catalogue."""


def spec_for(event: str) -> EventSpec:
    """The catalogue entry for `event`."""
    try:
        return CATALOGUE[event]
    except KeyError:
        raise UnknownEventError(event) from None
