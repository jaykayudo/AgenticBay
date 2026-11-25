"""AdminNotifier: email the admins who hold given roles (D-60).

`notify` stages an outbox event in the caller's transaction, so admins hear
about a change only if it commits; the handler emails every active admin with
one of the roles. Admin events are email-only catalogue events (no in-app rows:
admins aren't users). `alert_now` is for callers without a transaction of their
own, such as the outbox dispatcher giving up on an event.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from pydantic_core import to_jsonable_python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin import AdminRole, AdminUser
from app.models.outbox import OutboxEvent
from app.notifications import delivery
from app.notifications.events import spec_for
from app.outbox import OutboxWriter, outbox_handler

ADMIN_NOTIFICATION = "admin.notification_requested"
MONEY_ROLES = (AdminRole.FINANCE, AdminRole.SUPERADMIN)


class AdminNotifier:
    """Admin alerts by role."""

    @staticmethod
    def notify(
        db: AsyncSession,
        event: str,
        roles: Iterable[AdminRole],
        data: dict[str, Any],
        *,
        about: uuid.UUID,
    ) -> OutboxEvent:
        """Email admins with `roles` once the caller's transaction commits."""
        spec_for(event)  # unknown events fail here, not in the worker
        return OutboxWriter.add(
            db,
            ADMIN_NOTIFICATION,
            aggregate_type="admin",
            aggregate_id=about,
            payload={
                "event": event,
                "roles": sorted(AdminRole(r).value for r in roles),
                "data": to_jsonable_python(data),
            },
        )

    @staticmethod
    async def alert_now(
        db: AsyncSession, event: str, roles: Iterable[AdminRole], data: dict[str, Any]
    ) -> int:
        """Queue the emails immediately; returns how many admins were emailed."""
        return await _send(db, event, [AdminRole(r) for r in roles], to_jsonable_python(data))


async def _send(db: AsyncSession, event: str, roles: list[AdminRole], data: dict[str, Any]) -> int:
    admins = await db.scalars(
        select(AdminUser).where(
            AdminUser.role.in_(roles),
            AdminUser.is_active.is_(True),
            AdminUser.deleted_at.is_(None),
        )
    )
    count = 0
    for admin in admins:
        delivery.enqueue_email(event, admin.email, data)
        count += 1
    return count


@outbox_handler(ADMIN_NOTIFICATION)
async def deliver_admin_notification(db: AsyncSession, event: OutboxEvent) -> None:
    """Queue the email for every active admin with one of the roles."""
    await _send(
        db,
        event.payload["event"],
        [AdminRole(r) for r in event.payload["roles"]],
        dict(event.payload.get("data") or {}),
    )
