from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from app.agents.user_agent.message_handlers.connect_handler import ConnectHandler
from app.agents.user_agent.message_handlers.error_handler import ErrorHandler
from app.agents.user_agent.message_handlers.input_handler import (
    InputAnsweredHandler,
    InputCancelledHandler,
    InputPrefilledHandler,
    InputRequiredHandler,
)
from app.agents.user_agent.message_handlers.job_handlers import (
    JobDoneHandler,
    JobUpdateHandler,
    SessionClosedHandler,
)
from app.agents.user_agent.message_handlers.payment_handler import (
    InvoiceExpiredHandler,
    InvoicePartiallyPaidHandler,
    InvoiceUpdateHandler,
    PaymentChainRequiredHandler,
    PaymentConfirmedHandler,
    PaymentRequiredHandler,
    PrincipalReleasedHandler,
)
from app.agents.user_agent.message_handlers.search_handler import SearchHandler
from app.agents.user_agent.message_handlers.service_handler import ServiceHandler

if TYPE_CHECKING:
    from app.agents.user_agent.agent import MarketplaceUserAgent

logger = logging.getLogger(__name__)
_HANDLER_MAP: dict[str, Any] = {
    "SEARCH_AGENT": SearchHandler,
    "CONNECT": ConnectHandler,
    "SERVICE_AGENT": ServiceHandler,
    "PAYMENT_REQUIRED": PaymentRequiredHandler,
    "PAYMENT_CONFIRMED": PaymentConfirmedHandler,
    "INVOICE_PARTIALLY_PAID": InvoicePartiallyPaidHandler,
    "INVOICE_EXPIRED": InvoiceExpiredHandler,
    "INVOICE_UPDATE": InvoiceUpdateHandler,
    "PAYMENT_CHAIN_REQUIRED": PaymentChainRequiredHandler,
    "PRINCIPAL_RELEASED": PrincipalReleasedHandler,
    "JOB_UPDATE": JobUpdateHandler,
    "JOB_DONE": JobDoneHandler,
    "SESSION_CLOSED": SessionClosedHandler,
    "ERROR": ErrorHandler,
    "INPUT_REQUIRED": InputRequiredHandler,
    "INPUT_PREFILLED": InputPrefilledHandler,
    "INPUT_ANSWERED": InputAnsweredHandler,
    "INPUT_CANCELLED": InputCancelledHandler,
}


class OrchestratorMessageDispatcher:
    """Routes orchestrator messages to their handler by message type."""

    def __init__(self, agent: MarketplaceUserAgent) -> None:
        self.agent = agent

    async def dispatch(self, message: dict[str, Any]) -> None:
        """Pick the handler for the message type and run it; unknown types are logged and ignored."""
        msg_type: str = message.get("type", "")
        handler_cls = _HANDLER_MAP.get(msg_type)

        if handler_cls is None:
            logger.warning(
                "[%s] No handler for orchestrator message type: %s", self.agent.session_id, msg_type
            )
            return

        handler = handler_cls(self.agent)
        await handler.handle(message)
