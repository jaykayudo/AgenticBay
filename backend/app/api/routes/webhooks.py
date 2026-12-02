"""Circle webhooks (GAP-WAL-04, GAP-SYS-03): `POST /webhooks/circle`, outside `/api`.

The route only verifies Circle's ECDSA signature over the raw body and hands the
notification on: `transactions.inbound` to the deposit sink, `transactions.outbound`
to the transfer it belongs to. Anything else (including Circle's test pings) is
acknowledged and ignored. The old `/api/webhooks/circle` route is gone.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.indexers.circle import handle_notification
from app.payments.providers.circle.webhook import CircleWebhookSignatureError, verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(route_class=CommittingRoute, prefix="/webhooks", tags=["webhooks"])


@router.post("/circle", include_in_schema=False)
async def handle_circle_webhook(
    request: Request, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Verify, then record the deposit or advance the transfer (idempotent)."""
    body = await request.body()
    try:
        await verify_signature(
            body,
            request.headers.get("x-circle-signature"),
            request.headers.get("x-circle-key-id"),
        )
    except CircleWebhookSignatureError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    try:
        payload: dict[str, Any] = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="The body isn't JSON.") from exc
    outcome = await handle_notification(db, payload)
    logger.info(
        "Circle %s %s: %s",
        payload.get("notificationType"),
        payload.get("notificationId"),
        outcome,
    )
    return {"received": True, "outcome": outcome}
