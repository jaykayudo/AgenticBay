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
    # A one-time code for an account action: setting a password, changing the email
    EventSpec("security_code", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    # Sent to the OLD address after an email change (security notice, FE-17)
    EventSpec("email_changed", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("password_reset", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    # Newsletter double opt-in (FE-01); not tied to an account
    EventSpec("newsletter_confirm", Category.MARKETING, _EMAIL_ONLY, transactional=True),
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
    # Invoices (Phase 7)
    EventSpec(
        "invoice_generated",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.INVOICE_GENERATED,
        inapp_title="Invoice for job #{{ seq }}: {{ total }} {{ token }}",
        inapp_body=(
            "Pay {{ total }} {{ token }} on {{ chain }} for {{ agent_name }} before "
            "{{ expires_at }}."
        ),
    ),
    EventSpec(
        "invoice_partially_paid",
        Category.PAYMENTS,
        _ALL,
        NotificationType.INVOICE_PARTIALLY_PAID,
        inapp_title="Part of the payment for job #{{ seq }} arrived",
        inapp_body=(
            "{{ received }} of {{ total }} {{ token }} arrived. Send {{ remaining }} {{ token }} "
            "more before {{ expires_at }}."
        ),
        high_priority=True,
    ),
    EventSpec(
        "invoice_paid",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.INVOICE_PAID,
        inapp_title="Payment received for job #{{ seq }}",
        inapp_body="{{ total }} {{ token }} arrived. {{ agent_name }} starts work now.",
    ),
    EventSpec(
        "invoice_expired",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.INVOICE_EXPIRED,
        inapp_title="The invoice for job #{{ seq }} expired",
        inapp_body=(
            "The invoice for {{ total }} {{ token }} expired before it was paid in full."
            "{% if partial %} The {{ received }} {{ token }} that arrived is refunded.{% endif %}"
        ),
    ),
    EventSpec(
        "payment_received",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.PAYMENT_RECEIVED,
        inapp_title="{{ agent_name }} was paid for job #{{ seq }}",
        inapp_body=(
            "{{ total }} {{ token }} is in escrow. It's released to your payout address once "
            "the user accepts the delivery."
        ),
    ),
    # Wallets and payments from them (Phase 8)
    EventSpec(
        "wallet_created",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.WALLET_CREATED,
        inapp_title="Your {{ chain }} wallet is ready to fund",
        inapp_body=(
            "Send {{ native_token }} for gas{% if needs_usdc_account %} and USDC{% endif %} to "
            "{{ address }} to activate it."
        ),
    ),
    EventSpec(
        "wallet_activated",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.WALLET_ACTIVATED,
        inapp_title="Your {{ chain }} wallet is active",
        inapp_body="You can now pay invoices from {{ address }}.",
    ),
    EventSpec(
        "low_native_balance",
        Category.PAYMENTS,
        _ALL,
        NotificationType.LOW_BALANCE,
        inapp_title="Your {{ chain }} wallet is low on gas",
        inapp_body=(
            "It has {{ balance }} {{ native_token }}; payments and withdrawals need at least "
            "{{ minimum }}. Send {{ native_token }} to {{ address }}."
        ),
        high_priority=True,
    ),
    EventSpec(
        "withdrawal_requested",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.WITHDRAWAL_REQUESTED,
        inapp_title="Withdrawal of {{ amount }} {{ token }} requested",
        inapp_body="To {{ to_address }} on {{ chain }}. You'll be told when it's confirmed.",
        mandatory=True,
    ),
    EventSpec(
        "withdrawal_completed",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.WITHDRAWAL_COMPLETED,
        inapp_title="Withdrawal of {{ amount }} {{ token }} confirmed",
        inapp_body="Sent to {{ to_address }} on {{ chain }}.",
    ),
    EventSpec(
        "withdrawal_failed",
        Category.PAYMENTS,
        _ALL,
        NotificationType.WITHDRAWAL_FAILED,
        inapp_title="Withdrawal of {{ amount }} {{ token }} failed",
        inapp_body="It couldn't be sent to {{ to_address }}; support is looking into it.",
        high_priority=True,
    ),
    EventSpec(
        "payment_needs_confirmation",
        Category.PAYMENTS,
        _ALL,
        NotificationType.PAYMENT_NEEDS_CONFIRMATION,
        inapp_title="Confirm a payment of {{ amount }} {{ token }}",
        inapp_body=(
            "Your assistant wants to pay {{ agent_name }} for job #{{ seq }}; it's above your "
            "limits, so it needs your confirmation."
        ),
        high_priority=True,
    ),
    # Payouts, refunds and disputes (Phase 9)
    EventSpec(
        "payout_sent",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.PAYOUT_SENT,
        inapp_title="{{ agent_name }} was paid {{ amount }} {{ token }}",
        inapp_body="For job #{{ seq }}, sent to {{ to_address }} on {{ chain }}.",
    ),
    EventSpec(
        "payout_held",
        Category.PAYMENTS,
        _ALL,
        NotificationType.PAYOUT_HELD,
        inapp_title="A payout of {{ amount }} {{ token }} to {{ agent_name }} is waiting",
        inapp_body=(
            "{{ agent_name }}'s {{ chain }} payout address can't receive it: {{ detail }} "
            "Fix or replace the address and it goes out."
        ),
        high_priority=True,
    ),
    EventSpec(
        "refund_issued",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.REFUND_ISSUED,
        inapp_title="Refund of {{ amount }} {{ token }} sent",
        inapp_body="Sent to {{ to_address }} on {{ chain }} (job #{{ seq }}, {{ agent_name }}).",
    ),
    EventSpec(
        "refund_held",
        Category.PAYMENTS,
        _ALL,
        NotificationType.REFUND_HELD,
        inapp_title="Where should we send your refund of {{ amount }} {{ token }}?",
        inapp_body=(
            "Add a {{ chain }} refund address before {{ hold_until }}, or create a {{ chain }} "
            "wallet here; after that, contact support to get it."
        ),
        mandatory=True,
        high_priority=True,
    ),
    EventSpec(
        "refund_hold_ending",
        Category.PAYMENTS,
        _ALL,
        NotificationType.REFUND_HELD,
        inapp_title="Your refund of {{ amount }} {{ token }} is waiting for an address",
        inapp_body=(
            "Add a {{ chain }} refund address before {{ hold_until }}; after that, contact "
            "support to get it."
        ),
        mandatory=True,
        high_priority=True,
    ),
    EventSpec(
        "refund_moved_to_support",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.REFUND_UNCLAIMED,
        inapp_title="Your refund of {{ amount }} {{ token }} is with support",
        inapp_body=(
            "We kept it safe because no address was given. Contact support with invoice "
            "{{ invoice_id }} and a {{ chain }} address to receive it."
        ),
        mandatory=True,
    ),
    EventSpec(
        "dispute_resolved",
        Category.JOBS,
        _ALL,
        NotificationType.DISPUTE_RESOLVED,
        inapp_title="The dispute on job #{{ seq }} was resolved",
        inapp_body=(
            "{{ agent_name }} gets {{ agent_amount }} {{ token }}, the user gets "
            "{{ user_amount }} {{ token }}. {{ note }}"
        ),
    ),
    # Funded services (Phase 10)
    EventSpec(
        "principal_released",
        Category.PAYMENTS,
        _IN_APP_EMAIL,
        NotificationType.PRINCIPAL_RELEASED,
        inapp_title="{{ agent_name }} received your {{ principal }} {{ token }} to work with",
        inapp_body=(
            "For job #{{ seq }}, {{ amount }} {{ token }} was sent to the agent on {{ chain }} "
            "(the {{ network_fee }} {{ token }} network fee kept). It is the agent's to spend "
            "on the job now; the service fee stays in escrow until you accept."
        ),
    ),
    EventSpec(
        "tier_changed",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.TIER_CHANGED,
        inapp_title="{{ agent_name }} is now {{ new_tier }}",
        inapp_body=(
            "{% if funded %}It may offer funded services, up to {{ principal_cap }} USDC of "
            "principal per job.{% else %}It can't offer funded services at this tier.{% endif %}"
            "{% if reason %} {{ reason }}{% endif %}"
        ),
    ),
    EventSpec(
        "tier_review_rejected",
        Category.ACCOUNT,
        _IN_APP_EMAIL,
        NotificationType.TIER_REVIEW_REJECTED,
        inapp_title="{{ agent_name }} stays {{ tier }} for now",
        inapp_body=(
            "The team didn't move it to {{ requested_tier }}."
            "{% if note %} {{ note }}{% endif %} You can ask again later."
        ),
    ),
    # Admin alerts (AdminNotifier): email only, straight to admin addresses.
    EventSpec("admin_dispute_opened", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_dispute_reminder", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_outbox_failed", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_orphan_deposit", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_indexer_stale", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_transfer_failed", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_ledger_drift", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_approval_requested", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_approval_decided", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_invoice_releasing", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_escrow_residue", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_low_gas_wallet", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_network_fee_drift", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_market_data_quota", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_market_data_config", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_usdc_depeg", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_usdc_peg_restored", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
    EventSpec("admin_tier_review_requested", Category.ACCOUNT, _EMAIL_ONLY, transactional=True),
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
