"""Notification layer: catalogue, templates, preferences, sender, outbox handler (D-32)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notifications import Notification, NotificationType
from app.models.outbox import OutboxEvent
from app.notifications import delivery, inapp
from app.notifications.email import TEMPLATE_DIR, render_email
from app.notifications.events import CATALOGUE, Category, Channel, UnknownEventError, spec_for
from app.notifications.handlers import deliver_notification
from app.notifications.preferences import ChannelSwitches, allows, merge, resolve
from app.notifications.sender import NOTIFICATION_REQUESTED, NotificationSender
from tests.conftest import make_user

SAMPLE_DATA: dict[str, dict[str, Any]] = {
    "email_sign_in_code": {"code": "123456", "expires_minutes": 10},
    "email_verification": {"code": "654321", "expires_minutes": 10},
    "security_code": {"code": "654321", "action": "set a password", "expires_minutes": 10},
    "email_changed": {
        "old_email": "old@example.com",
        "new_email": "new@example.com",
        "support_url": "https://app/support",
    },
    "password_reset": {"reset_url": "https://app/reset?token=t", "expires_minutes": 30},
    "newsletter_confirm": {
        "confirm_url": "https://app/newsletter/confirm?token=c",
        "unsubscribe_url": "https://app/newsletter/unsubscribe?token=u",
    },
    "welcome": {"display_name": "Ada"},
    "password_changed": {"changed_at": "2026-11-24 10:00 UTC"},
    "api_key_created": {
        "key_name": "ci",
        "key_prefix": "ag_live_abc",
        "environment": "PRODUCTION",
        "ip": None,
        "occurred_at": "2026-11-24 10:00:00 UTC",
    },
    "agent_listing_reviewed": {
        "agent_id": "x",
        "agent_name": "Summarizer",
        "approved": False,
        "reason": "Missing docs <script>",
    },
    "agent_health_degraded": {
        "agent_id": "x",
        "base_url": "https://a",
        "reason": "timeout",
        "max_failures": 5,
    },
    "agent_suspended": {
        "agent_id": "x",
        "base_url": "https://a",
        "reason": "500",
        "failure_count": 5,
    },
    "admin_message": {"title": "Hello", "body": "Maintenance tonight"},
    "job_delivered": {
        "job_id": "j",
        "session_id": "s",
        "seq": 2,
        "agent_name": "Summarizer",
        "action": "summarize",
        "session_url": "http://localhost:3000/sessions/s",
        "accept_deadline": "2026-11-26 10:00 UTC",
    },
    "job_auto_accepted": {
        "job_id": "j",
        "session_id": "s",
        "seq": 2,
        "agent_name": "Summarizer",
        "action": "summarize",
        "session_url": "http://localhost:3000/sessions/s",
    },
    "job_cancelled": {
        "job_id": "j",
        "session_id": "s",
        "seq": 2,
        "agent_name": "Summarizer",
        "action": "summarize",
        "session_url": "http://localhost:3000/sessions/s",
        "reason_text": "You cancelled it before work started.",
    },
    "job_failed": {
        "job_id": "j",
        "session_id": "s",
        "seq": 2,
        "agent_name": "Summarizer",
        "action": "summarize",
        "session_url": "http://localhost:3000/sessions/s",
        "reason": "Upstream API down",
    },
    "session_closed": {"session_id": "s", "agent_name": None, "reason_text": "Idle 24 hours."},
    "dispute_opened": {
        "dispute_id": "d",
        "job_id": "j",
        "seq": 1,
        "agent_name": "Summarizer",
        "reason": "WRONG_RESULT",
        "description": "Summary of another <b>document</b>",
    },
    "review_received": {
        "agent_id": "a",
        "agent_name": "Summarizer",
        "job_id": "j",
        "seq": 1,
        "rating": 4,
        "comment": None,
    },
    "admin_dispute_opened": {
        "dispute_id": "d",
        "job_id": "j",
        "seq": 1,
        "agent_name": "Summarizer",
        "reason": "WRONG_RESULT",
        "description": "Wrong document",
        "admin_url": "http://localhost:3000/admin/disputes/d",
    },
    "admin_dispute_reminder": {
        "dispute_id": "d",
        "seq": 1,
        "agent_name": "Summarizer",
        "status": "OPEN",
        "opened_at": "2026-11-24 10:00 UTC",
        "waiting_hours": 25,
        "admin_url": "http://localhost:3000/admin/disputes/d",
    },
    "admin_outbox_failed": {
        "event_id": "e",
        "event_type": "job.accepted",
        "attempts": 10,
        "last_error": "boom",
    },
}
SAMPLE_DATA["acceptance_window_ending"] = SAMPLE_DATA["job_delivered"]
SAMPLE_DATA["agent_action_required"] = {
    "agent_id": "a",
    "agent_name": "Summarizer",
    "action": "Add a payout address",
    "detail": "Hidden from search until it can be paid.",
}
_INVOICE = {
    "invoice_id": "inv-1",
    "job_id": "job-1",
    "session_id": "s-1",
    "seq": 1,
    "agent_name": "Summarizer",
    "chain": "ARC",
    "token": "USDC",
    "total": "2.5",
    "received": "1",
    "remaining": "1.5",
    "expires_at": "2026-11-25 12:00 UTC",
    "session_url": "https://app.example.com/sessions/s-1",
    "partial": True,
}
for _event in (
    "invoice_generated",
    "invoice_partially_paid",
    "invoice_paid",
    "invoice_expired",
    "payment_received",
):
    SAMPLE_DATA[_event] = _INVOICE
SAMPLE_DATA["admin_orphan_deposit"] = {
    "chain": "STELLAR",
    "token": "USDC",
    "amount": "5",
    "to_address": "GABC",
    "to_ref": "12",
    "from_address": "GXYZ",
    "tx_hash": "abc",
    "admin_url": "https://app.example.com/admin/deposits",
}
SAMPLE_DATA["admin_indexer_stale"] = {
    "indexer": "simulated-arc",
    "chain": "ARC",
    "last_seen": None,
    "threshold_seconds": 120,
}
_WALLET = {
    "chain": "SOLANA",
    "address": "So1ana",
    "native_token": "SOL",
    "needs_usdc_account": True,
    "balance": "0.0001",
    "minimum": "0.001",
}
for _event in ("wallet_created", "wallet_activated", "low_native_balance"):
    SAMPLE_DATA[_event] = _WALLET
_WITHDRAWAL = {
    "transfer_id": "t-1",
    "chain": "ARC",
    "token": "USDC",
    "amount": "5",
    "to_address": "0xabc",
    "explorer_url": "https://explorer/tx/1",
}
for _event in ("withdrawal_requested", "withdrawal_completed", "withdrawal_failed"):
    SAMPLE_DATA[_event] = _WITHDRAWAL
SAMPLE_DATA["payment_needs_confirmation"] = {**_INVOICE, "amount": "2.5"}
SAMPLE_DATA["admin_transfer_failed"] = {
    **_WITHDRAWAL,
    "kind": "WITHDRAWAL",
    "attempts": 5,
    "last_error": "rpc down",
    "admin_url": "https://app/admin/transfers/t-1",
}
SAMPLE_DATA["admin_ledger_drift"] = {
    "chain": "ARC",
    "token": "USDC",
    "address": "0xabc",
    "ledger_base": "1",
    "polled_base": "2",
    "difference_base": "1",
}
SAMPLE_DATA["api_key_revoked"] = SAMPLE_DATA["api_key_rotated"] = SAMPLE_DATA["api_key_created"]
_PAYOUT = {
    "transfer_id": "t-1",
    "agent_id": "a-1",
    "agent_name": "Summarizer",
    "job_id": "j-1",
    "seq": 1,
    "chain": "STELLAR",
    "token": "USDC",
    "amount": "9.49",
    "to_address": "GABC",
    "explorer_url": "https://explorer/tx/1",
    "detail": "Add a USDC trustline to the account.",
    "dashboard_url": "https://app/dashboard/agents/a-1/payouts",
}
SAMPLE_DATA["payout_sent"] = SAMPLE_DATA["payout_held"] = _PAYOUT
_REFUND = {
    "invoice_id": "inv-1",
    "job_id": "j-1",
    "seq": 1,
    "agent_name": "Summarizer",
    "chain": "SOLANA",
    "token": "USDC",
    "amount": "4.99",
    "hold_until": "2026-11-26 10:00 UTC",
    "invoice_url": "https://app/invoices/inv-1",
    "support_url": "https://app/support",
    "to_address": "So1ana",
    "explorer_url": "",
}
for _event in ("refund_issued", "refund_held", "refund_hold_ending", "refund_moved_to_support"):
    SAMPLE_DATA[_event] = _REFUND
SAMPLE_DATA["principal_released"] = {
    "invoice_id": "inv-1",
    "job_id": "j-1",
    "session_id": "s-1",
    "seq": 1,
    "agent_name": "Buyer Bot",
    "chain": "ARC",
    "token": "USDC",
    "amount": "99.99",
    "principal": "100",
    "network_fee": "0.01",
    "explorer_url": "",
    "session_url": "https://app/sessions/s-1",
}
SAMPLE_DATA["tier_changed"] = {
    "agent_id": "a-1",
    "agent_name": "Buyer Bot",
    "old_tier": "LEVEL_1",
    "new_tier": "LEVEL_2",
    "funded": True,
    "principal_cap": "500",
    "reason": "Reviewed.",
    "dashboard_url": "https://app/dashboard/agents/a-1",
}
SAMPLE_DATA["tier_review_rejected"] = {
    "agent_id": "a-1",
    "agent_name": "Buyer Bot",
    "requested_tier": "LEVEL_3",
    "tier": "LEVEL_2",
    "note": "Come back after 50 jobs.",
    "dashboard_url": "https://app/agent-dashboard/agents/a-1",
}
SAMPLE_DATA["admin_tier_review_requested"] = {
    "agent_name": "Buyer Bot",
    "current_tier": "LEVEL_1",
    "requested_tier": "LEVEL_2",
    "note": "Ran 40 jobs without a dispute.",
    "links": ["https://example.com/case-study"],
    "admin_url": "https://app/admin/tier-reviews",
}
SAMPLE_DATA["dispute_resolved"] = {
    "dispute_id": "d",
    "job_id": "j",
    "seq": 1,
    "agent_name": "Summarizer",
    "outcome": "SPLIT",
    "agent_amount": "6",
    "user_amount": "4",
    "token": "USDC",
    "note": "Half the summary was wrong.",
}
SAMPLE_DATA["admin_approval_requested"] = {
    "kind": "FEE_WITHDRAWAL",
    "summary": "10 USDC on ARC from FEES platform_fee to 0xabc (Treasury)",
    "reason": "Monthly sweep",
    "requested_by": "fin@ops.io",
    "admin_url": "https://app/admin/approvals/1",
}
SAMPLE_DATA["admin_approval_decided"] = {
    **SAMPLE_DATA["admin_approval_requested"],
    "decision": "rejected",
    "decided_by": "root@ops.io",
    "note": "Wrong address",
}
SAMPLE_DATA["admin_invoice_releasing"] = {
    "invoice_id": "inv-1",
    "chain": "ARC",
    "hours": 6,
    "since": "2026-11-25 10:00 UTC",
    "admin_url": "https://app/admin/invoices/inv-1",
}
SAMPLE_DATA["admin_escrow_residue"] = {
    "invoice_id": "inv-1",
    "status": "DISBURSED",
    "chain": "ARC",
    "token": "USDC",
    "address": "0xabc",
    "balance": "10000",
    "admin_url": "https://app/admin/invoices/inv-1",
}
SAMPLE_DATA["admin_low_gas_wallet"] = {
    "chain": "SOLANA",
    "address": "So1ana",
    "token": "SOL",
    "balance": "1000",
    "threshold": "50000000",
}
SAMPLE_DATA["admin_network_fee_drift"] = {
    "chain": "ARC",
    "token": "USDC",
    "collected": "10000",
    "gas_spent": "20000",
    "ratio": "0.50",
    "threshold": "1.00",
    "collected_usd": "0.30",
    "gas_spent_usd": "0.60",
    "price_as_of": "2026-12-09T16:00:00+00:00",
    "attribution": "Data provided by CoinMarketCap.com",
}
SAMPLE_DATA["admin_market_data_quota"] = {
    "provider": "cmc",
    "code": "1009",
    "message": "daily credit limit reached",
    "period": "daily",
    "paused_until": "2026-12-10 00:00 UTC",
}
SAMPLE_DATA["admin_usdc_depeg"] = {
    "price": "0.9712",
    "as_of": "2026-12-09 16:00 UTC",
    "low": "0.99",
    "high": "1.01",
    "refreshes": "3",
    "attribution": "Data provided by CoinMarketCap.com",
}
SAMPLE_DATA["admin_usdc_peg_restored"] = {**SAMPLE_DATA["admin_usdc_depeg"], "price": "0.9998"}
SAMPLE_DATA["admin_market_data_config"] = {
    "provider": "cmc",
    "code": "1002",
    "message": "API key missing",
    "period": "",
    "paused_until": "2026-12-09 17:00 UTC",
}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    record: dict[str, list[Any]] = {"emails": [], "published": []}

    def fake_enqueue_email(event: str, to: str, data: dict[str, Any]) -> None:
        record["emails"].append((event, to, data))

    async def fake_publish(user_id: Any, payload: dict[str, Any]) -> int:
        record["published"].append((str(user_id), payload))
        return 1

    monkeypatch.setattr(delivery, "enqueue_email", fake_enqueue_email)
    monkeypatch.setattr(inapp, "publish", fake_publish)
    return record


# ── Catalogue and templates ───────────────────────────────────────────────────


def test_every_event_has_sample_data() -> None:
    assert set(CATALOGUE) == set(SAMPLE_DATA)


@pytest.mark.parametrize(
    "event", sorted(name for name, spec in CATALOGUE.items() if Channel.EMAIL in spec.channels)
)
def test_every_email_event_renders_text_and_html(event: str) -> None:
    message = render_email(event, "user@example.com", SAMPLE_DATA[event])

    assert message.to == ["user@example.com"]
    assert message.subject and "\n" not in message.subject
    assert message.text.strip() and "<p>" not in message.text
    assert message.html and message.html.startswith("<!doctype html>")


def test_html_is_escaped_but_text_is_not() -> None:
    message = render_email(
        "agent_listing_reviewed", "o@example.com", SAMPLE_DATA["agent_listing_reviewed"]
    )
    assert "&lt;script&gt;" in (message.html or "")
    assert "<script>" in message.text


def test_no_orphan_templates() -> None:
    names = {path.name.split(".")[0] for path in TEMPLATE_DIR.iterdir()} - {"_layout"}
    assert names <= set(CATALOGUE)


def test_unknown_event() -> None:
    with pytest.raises(UnknownEventError):
        spec_for("no_such_event")


# ── Preferences ───────────────────────────────────────────────────────────────


def test_defaults_and_overrides() -> None:
    prefs = resolve({"JOBS": {"email": False}, "BOGUS": {"email": True}, "PAYMENTS": {"fax": True}})
    assert prefs[Category.JOBS][Channel.EMAIL] is False
    assert prefs[Category.JOBS][Channel.IN_APP] is True
    assert prefs[Category.MARKETING][Channel.EMAIL] is False


def test_mandatory_events_ignore_preferences() -> None:
    prefs = resolve({"ACCOUNT": {"email": False}})
    assert allows(prefs, spec_for("password_changed"), Channel.EMAIL)
    assert not allows(prefs, spec_for("welcome"), Channel.EMAIL)
    assert not allows(prefs, spec_for("admin_message"), Channel.EMAIL), "channel not offered"


def test_merge_keeps_unrelated_switches() -> None:
    merged = merge(
        {"JOBS": {"push": False}},
        {
            Category.JOBS: ChannelSwitches(email=False),
            Category.PAYMENTS: ChannelSwitches(push=True),
        },
    )
    assert merged == {"JOBS": {"push": False, "email": False}, "PAYMENTS": {"push": True}}


# ── Sender ────────────────────────────────────────────────────────────────────


async def test_notify_writes_an_outbox_event(db_session: AsyncSession) -> None:
    user_id = uuid.uuid4()
    NotificationSender(db_session).welcome(user_id, "Ada")
    await db_session.commit()

    event = await db_session.scalar(select(OutboxEvent))
    assert event is not None
    assert (event.event_type, event.aggregate_id) == (NOTIFICATION_REQUESTED, user_id)
    assert event.payload == {"event": "welcome", "data": {"display_name": "Ada"}}


def test_transactional_events_never_go_through_the_outbox(sent: dict[str, list[Any]]) -> None:
    with pytest.raises(ValueError, match="transactional"):
        NotificationSender(None).notify("password_reset", uuid.uuid4())  # type: ignore[arg-type]
    NotificationSender.password_reset("a@example.com", "https://app/reset?token=t", 30)
    assert sent["emails"] == [
        (
            "password_reset",
            "a@example.com",
            {"reset_url": "https://app/reset?token=t", "expires_minutes": 30},
        )
    ]


# ── Outbox handler ────────────────────────────────────────────────────────────


async def _event(db: AsyncSession, user_id: uuid.UUID, event: str) -> OutboxEvent:
    outbox_event = NotificationSender(db).notify(event, user_id, SAMPLE_DATA[event])
    await db.flush()
    return outbox_event


async def test_handler_stores_publishes_and_emails(
    db_session: AsyncSession, sent: dict[str, list[Any]]
) -> None:
    user = await make_user(db_session, display_name="Ada")
    event = await _event(db_session, user.id, "agent_listing_reviewed")

    await deliver_notification(db_session, event)

    stored = await db_session.get(Notification, event.id)
    assert stored is not None
    assert stored.notification_type == NotificationType.AGENT_LISTING_REVIEWED
    assert stored.title == "Summarizer was rejected"
    assert sent["published"][0][0] == str(user.id)
    assert sent["emails"][0][0:2] == ("agent_listing_reviewed", user.email)
    assert sent["emails"][0][2]["display_name"] == "Ada"


async def test_handler_is_idempotent(db_session: AsyncSession, sent: dict[str, list[Any]]) -> None:
    user = await make_user(db_session)
    event = await _event(db_session, user.id, "welcome")

    await deliver_notification(db_session, event)
    await deliver_notification(db_session, event)

    rows = list(
        await db_session.scalars(select(Notification).where(Notification.user_id == user.id))
    )
    assert len(rows) == 1


async def test_preferences_switch_email_off_but_not_security(
    db_session: AsyncSession, sent: dict[str, list[Any]]
) -> None:
    user = await make_user(db_session, notification_preferences={"ACCOUNT": {"email": False}})

    await deliver_notification(db_session, await _event(db_session, user.id, "welcome"))
    await deliver_notification(db_session, await _event(db_session, user.id, "password_changed"))

    assert [email[0] for email in sent["emails"]] == ["password_changed"]


async def test_deleted_user_gets_nothing(
    db_session: AsyncSession, sent: dict[str, list[Any]]
) -> None:
    event = await _event(db_session, uuid.uuid4(), "welcome")
    await deliver_notification(db_session, event)
    assert sent == {"emails": [], "published": []}
