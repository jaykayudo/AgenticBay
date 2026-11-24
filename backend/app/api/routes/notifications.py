from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.deps import AdminContext, require_admin
from app.api.dependencies.auth import get_current_access_token
from app.api.deps import get_session
from app.api.routes.agents import get_active_user
from app.auth.jwt import AccessTokenPayload
from app.core.config import settings
from app.models.admin import AdminRole
from app.models.notifications import Notification, NotificationType
from app.models.push_subscriptions import PushSubscription
from app.models.users import User
from app.notifications.events import Category, Channel
from app.notifications.preferences import ChannelSwitches, merge, resolve
from app.notifications.push import push_enabled
from app.notifications.realtime import notification_hub
from app.notifications.sender import NotificationSender
from app.services.notification_service import NotificationService

router = APIRouter(prefix="/notifications", tags=["notifications"])


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class PaginationMeta(APIModel):
    total: int
    page: int
    page_size: int = Field(alias="pageSize")
    has_next: bool = Field(alias="hasNext")


class NotificationRead(APIModel):
    id: UUID
    notification_type: NotificationType = Field(alias="notificationType")
    title: str
    body: str
    data: dict[str, Any]
    is_read: bool = Field(alias="isRead")
    read_at: datetime | None = Field(alias="readAt")
    created_at: datetime = Field(alias="createdAt")


class NotificationListResponse(APIModel):
    items: list[NotificationRead]
    unread_count: int = Field(alias="unreadCount")
    meta: PaginationMeta


class SendNotificationRequest(APIModel):
    user_id: UUID = Field(alias="userId")
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)


class QueuedResponse(APIModel):
    queued: bool


class ReadAllResponse(APIModel):
    updated: int


class PreferencesRead(APIModel):
    """Every category with each channel's switch (defaults filled in)."""

    categories: dict[Category, dict[Channel, bool]]


class PreferencesUpdate(APIModel):
    """Switches to change; omitted categories and channels keep their value."""

    categories: dict[Category, ChannelSwitches]


class VapidPublicKeyRead(APIModel):
    public_key: str = Field(alias="publicKey")


class PushKeys(APIModel):
    p256dh: str = Field(min_length=1, max_length=255)
    auth: str = Field(min_length=1, max_length=255)


class PushSubscriptionCreate(APIModel):
    """The browser's PushSubscription.toJSON()."""

    endpoint: str = Field(min_length=1, max_length=2048, pattern=r"^https://")
    keys: PushKeys


class PushSubscriptionRead(APIModel):
    id: UUID
    endpoint: str
    created_at: datetime = Field(alias="createdAt")


def _preferences_read(user: User) -> PreferencesRead:
    return PreferencesRead(categories=resolve(user.notification_preferences))


def serialize_notification(notification: Notification) -> NotificationRead:
    return NotificationRead(
        id=notification.id,
        notificationType=notification.notification_type,
        title=notification.title,
        body=notification.body,
        data=notification.data,
        isRead=notification.is_read,
        readAt=notification.read_at,
        createdAt=notification.created_at,
    )


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    unread_only: bool = Query(default=False, alias="unreadOnly"),
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> NotificationListResponse:
    result = await NotificationService(db).list_notifications(
        current_user, page=page, page_size=page_size, unread_only=unread_only
    )
    return NotificationListResponse(
        items=[serialize_notification(notification) for notification in result.notifications],
        unreadCount=result.unread_count,
        meta=PaginationMeta(
            total=result.meta.total,
            page=result.meta.page,
            pageSize=result.meta.page_size,
            hasNext=result.meta.has_next,
        ),
    )


@router.get("/preferences", response_model=PreferencesRead)
async def get_notification_preferences(
    current_user: User = Depends(get_active_user),
) -> PreferencesRead:
    """The user's channel switches per category. Security notices are always emailed."""
    return _preferences_read(current_user)


@router.put("/preferences", response_model=PreferencesRead)
async def update_notification_preferences(
    payload: PreferencesUpdate,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> PreferencesRead:
    """Change channel switches; returns the full resolved matrix."""
    current_user.notification_preferences = merge(
        current_user.notification_preferences, payload.categories
    )
    await db.flush()
    return _preferences_read(current_user)


@router.get("/push/vapid-public-key", response_model=VapidPublicKeyRead)
async def get_vapid_public_key() -> VapidPublicKeyRead:
    """The applicationServerKey the browser needs to subscribe (503 when push is off)."""
    if not push_enabled():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Web Push is not configured.")
    return VapidPublicKeyRead(publicKey=settings.VAPID_PUBLIC_KEY)


@router.post(
    "/push/subscriptions",
    response_model=PushSubscriptionRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_push_subscription(
    payload: PushSubscriptionCreate,
    request: Request,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> PushSubscriptionRead:
    """Register this browser; re-subscribing an endpoint moves it to the current user."""
    subscription = await db.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == payload.endpoint)
    )
    if subscription is None:
        subscription = PushSubscription(endpoint=payload.endpoint, failed_count=0)
        db.add(subscription)
    subscription.user_id = current_user.id
    subscription.p256dh = payload.keys.p256dh
    subscription.auth = payload.keys.auth
    subscription.user_agent = request.headers.get("user-agent")
    subscription.failed_count = 0
    await db.flush()
    await db.refresh(subscription)
    return PushSubscriptionRead(
        id=subscription.id, endpoint=subscription.endpoint, createdAt=subscription.created_at
    )


@router.delete("/push/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_push_subscription(
    subscription_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Unsubscribe one of the user's browsers."""
    subscription = await db.get(PushSubscription, subscription_id)
    if subscription is None or subscription.user_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Push subscription not found.")
    await db.delete(subscription)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{notification_id}/read", response_model=NotificationRead)
async def mark_notification_read(
    notification_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> NotificationRead:
    try:
        notification = await NotificationService(db).mark_read(current_user, notification_id)
        return serialize_notification(notification)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch("/read-all", response_model=ReadAllResponse)
async def mark_all_notifications_read(
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> ReadAllResponse:
    updated = await NotificationService(db).mark_all_read(current_user)
    return ReadAllResponse(updated=updated)


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_notification(
    notification_id: UUID,
    current_user: User = Depends(get_active_user),
    db: AsyncSession = Depends(get_session),
) -> Response:
    try:
        await NotificationService(db).delete_notification(current_user, notification_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/send", status_code=status.HTTP_202_ACCEPTED, response_model=QueuedResponse)
async def send_internal_notification(
    payload: SendNotificationRequest,
    admin: AdminContext = Depends(require_admin(AdminRole.OPS, AdminRole.SUPERADMIN)),
    db: AsyncSession = Depends(get_session),
) -> QueuedResponse:
    """Queue a free-text in-app message to one user (OPS or SUPERADMIN)."""
    NotificationSender(db).admin_message(
        payload.user_id, title=payload.title, body=payload.body, data=payload.data
    )
    audit.record(
        db,
        actor_id=admin.admin.id,
        action="notification.send",
        target_type="user",
        target_id=payload.user_id,
        after={"title": payload.title},
        ip=admin.ip,
    )
    return QueuedResponse(queued=True)


@router.websocket("/ws")
async def notifications_websocket(websocket: WebSocket) -> None:
    token = websocket.query_params.get("token")
    if not token:
        await websocket.close(code=4001)
        return

    try:
        payload: AccessTokenPayload = await get_current_access_token(token)
        user_id = UUID(payload.sub)
    except Exception:
        await websocket.close(code=4001)
        return

    await notification_hub.connect(user_id, websocket)
    try:
        while True:
            # Any client message (the web app pings) keeps the user marked online.
            await websocket.receive_text()
            await notification_hub.heartbeat(user_id)
    except WebSocketDisconnect:
        pass
    finally:
        notification_hub.disconnect(user_id, websocket)
