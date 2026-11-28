"""In-app channel: the Notification row and its realtime publish on `notify:{user_id}`."""

from __future__ import annotations

import json
import uuid
from typing import Any

from jinja2 import Environment, StrictUndefined
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.models.notifications import Notification
from app.notifications.email import base_context
from app.notifications.events import EventSpec

CHANNEL_PREFIX = "notify"
_strings = Environment(autoescape=False, undefined=StrictUndefined)


def channel_for(user_id: uuid.UUID | str) -> str:
    """The Redis pub/sub channel for a user's notifications."""
    return f"{CHANNEL_PREFIX}:{user_id}"


def serialize(notification: Notification) -> dict[str, Any]:
    """The JSON shape sent over the notification socket."""
    return {
        "id": str(notification.id),
        "type": notification.notification_type.value,
        "title": notification.title,
        "body": notification.body,
        "data": notification.data,
        "isRead": notification.is_read,
        "readAt": notification.read_at.isoformat() if notification.read_at else None,
        "createdAt": notification.created_at.isoformat() if notification.created_at else None,
    }


def render_texts(spec: EventSpec, data: dict[str, Any]) -> tuple[str, str]:
    """The event's in-app (and push) title and body."""
    context = {**base_context(), **data}
    title = _strings.from_string(spec.inapp_title).render(context)[:255]
    return title, _strings.from_string(spec.inapp_body).render(context)


async def store(
    db: AsyncSession,
    *,
    notification_id: uuid.UUID,
    user_id: uuid.UUID,
    spec: EventSpec,
    data: dict[str, Any],
) -> Notification:
    """Insert the in-app row once: a retried event reuses its id and finds the row."""
    existing = await db.get(Notification, notification_id)
    if existing is not None:
        return existing
    if spec.notification_type is None:
        raise ValueError(f"{spec.name} has no in-app notification type")
    title, body = render_texts(spec, data)
    notification = Notification(
        id=notification_id,
        user_id=user_id,
        notification_type=spec.notification_type,
        title=title,
        body=body,
        # The event name lets the web app pick the notification's action (D-121)
        data={**data, "event": spec.name},
    )
    db.add(notification)
    await db.flush()
    await db.refresh(notification)
    return notification


async def publish(user_id: uuid.UUID | str, payload: dict[str, Any]) -> int:
    """Send `payload` to every web instance; returns how many instances listened."""
    return int(await (await get_redis()).publish(channel_for(user_id), json.dumps(payload)))
