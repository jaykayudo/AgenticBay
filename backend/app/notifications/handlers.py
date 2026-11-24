"""Outbox handler that fans a requested notification out to its channels."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.models.users import User
from app.notifications import delivery, inapp
from app.notifications.events import Channel, spec_for
from app.notifications.preferences import allows, resolve
from app.notifications.sender import NOTIFICATION_REQUESTED
from app.outbox import outbox_handler


@outbox_handler(NOTIFICATION_REQUESTED)
async def deliver_notification(db: AsyncSession, event: OutboxEvent) -> None:
    """In-app row and realtime publish, then queue email (and push, Phase 3 §4) per preferences.

    Idempotent: the in-app row's id is the outbox event id.
    """
    spec = spec_for(event.payload["event"])
    data = dict(event.payload.get("data") or {})
    user = await db.get(User, event.aggregate_id)
    if user is None:
        return  # account deleted since; nothing to deliver
    preferences = resolve(user.notification_preferences)

    if allows(preferences, spec, Channel.IN_APP):
        notification = await inapp.store(
            db, notification_id=event.id, user_id=user.id, spec=spec, data=data
        )
        await inapp.publish(user.id, inapp.serialize(notification))

    if allows(preferences, spec, Channel.EMAIL) and user.email:
        delivery.enqueue_email(spec.name, user.email, {**data, "display_name": user.display_name})
