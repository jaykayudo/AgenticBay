"""Circle webhooks: verified and acknowledged; processing is rebuilt in Phase 11.

(The duplicate `/api/v1/webhooks/circle` route is gone, GAP-SYS-03.)
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from app.payments.providers.circle.webhook import CircleWebhookSignatureError, verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/circle", include_in_schema=False)
async def handle_circle_webhook(request: Request) -> dict[str, Any]:
    """Verify the signature (fails closed without CIRCLE_WEBHOOK_SECRET) and acknowledge."""
    body = await request.body()
    try:
        verify_signature(body, request.headers.get("x-circle-signature"))
    except CircleWebhookSignatureError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    payload: dict[str, Any] = await request.json()
    logger.info(
        "Circle webhook %s received (processing arrives in Phase 11)",
        payload.get("notificationType"),
    )
    return {"received": True}
