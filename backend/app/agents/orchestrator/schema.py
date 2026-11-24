# schemas/messages.py
from __future__ import annotations

import enum
import json
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field


# ─────────────────────────────────────────────────
# BASE
# ─────────────────────────────────────────────────
class BaseMessage(BaseModel):
    """Root for all messages in the system"""

    model_config = ConfigDict(use_enum_values=True)

    def to_text(self) -> str:
        """
        All communication is wrapped as text.
        Even JSON is encapsulated as a string.
        """
        return self.model_dump_json()

    @classmethod
    def from_text(cls, text: str) -> BaseMessage:
        """Parse a message of this type from its JSON text."""
        return cls.model_validate_json(text)


# ─────────────────────────────────────────────────
# ═══════════════════════════════════════════════
# ORCHESTRATOR ←→ USER AGENT  (WebSocket)
# ═══════════════════════════════════════════════
# ─────────────────────────────────────────────────


# ══════════════
# USER → ORCHESTRATOR REQUESTS
# ══════════════


class StartRequestData(BaseModel):
    """Payload of START: the user's API key, which identifies the paying user."""

    user_api_key: str


class StartRequest(BaseMessage):
    """User agent → orchestrator: open a job session."""

    type: Literal["START"]
    data: StartRequestData


class SearchAgentRequestData(BaseModel):
    """Payload of SEARCH_AGENT: what the user wants, in natural language."""

    message: str  # natural language e.g "i want to buy a car"


class SearchAgentRequest(BaseMessage):
    """User agent → orchestrator: find service agents for a request."""

    type: Literal["SEARCH_AGENT"]
    data: SearchAgentRequestData


class ConnectAgentRequestData(BaseModel):
    """Payload of CONNECT_AGENT: the marketplace id of the chosen agent."""

    agent_id: str


class ConnectAgentRequest(BaseMessage):
    """User agent → orchestrator: connect this session to one service agent."""

    type: Literal["CONNECT_AGENT"]
    data: ConnectAgentRequestData


class ServiceAgentRequestData(BaseModel):
    """Payload of SERVICE_AGENT: a command for the connected agent and its arguments."""

    command: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ServiceAgentRequest(BaseMessage):
    """User agent → orchestrator: forward a command to the connected service agent."""

    type: Literal["SERVICE_AGENT"]
    data: ServiceAgentRequestData


class PaymentSuccessfulRequestData(BaseModel):
    """Payload of PAYMENT_SUCCESSFUL: the invoice the user says they paid."""

    invoice_id: str


class PaymentSuccessfulRequest(BaseMessage):
    """User agent → orchestrator: the user paid an invoice; check it and notify the agent."""

    type: Literal["PAYMENT_SUCCESSFUL"]
    data: PaymentSuccessfulRequestData


class CloseRequest(BaseMessage):
    """User agent → orchestrator: close the session."""

    type: Literal["CLOSE"]
    data: dict[str, Any] | None = None


# Union of all possible inbound messages from user agent
UserAgentMessage = (
    StartRequest
    | SearchAgentRequest
    | ConnectAgentRequest
    | ServiceAgentRequest
    | PaymentSuccessfulRequest
    | CloseRequest
)


# ══════════════
# ORCHESTRATOR → USER AGENT RESPONSES
# ══════════════


class AgentSearchResult(BaseModel):
    """One service agent in a SEARCH_AGENT response."""

    id: str
    name: str
    description: str
    rating: float
    pricing: dict[str, Any]  # e.g {"summarization": 90, "extraction": 30}


class StartResponseData(BaseModel):
    """Payload of the START response: the new session id and its WebSocket token."""

    job_session_id: str
    job_session_auth_token: str
    next_suggested_command: Literal["SEARCH_AGENT"] = "SEARCH_AGENT"


class StartResponse(BaseMessage):
    """Orchestrator → user agent: the session is open."""

    type: Literal["START"]
    data: StartResponseData


class SearchAgentResponseData(BaseModel):
    """Payload of the SEARCH_AGENT response: matching agents, best first."""

    agents: list[AgentSearchResult]
    next_suggested_command: Literal["CONNECT_AGENT"] = "CONNECT_AGENT"


class SearchAgentResponse(BaseMessage):
    """Orchestrator → user agent: search results."""

    type: Literal["SEARCH_AGENT"]
    data: SearchAgentResponseData


class ConnectResponseData(BaseModel):
    """Payload of the CONNECT response: the agent's capability document."""

    agent_id: str
    capabilities: str  # raw capability document text
    next_suggested_command: Literal["SERVICE_AGENT"] = "SERVICE_AGENT"


class ConnectResponse(BaseMessage):
    """Orchestrator → user agent: the service agent is connected."""

    type: Literal["CONNECT"]
    data: ConnectResponseData


class PaymentInfo(BaseModel):
    """Where and on which chain to pay an invoice."""

    invoice_id: str
    invoice_wallet: str  # escrow wallet address — send USDC directly here
    blockchain: str = "ARC-TESTNET"


class PaymentResponseData(BaseModel):
    """Payload of PAYMENT: the amount, what it is for, and where to pay."""

    amount: float
    description: str
    payment_info: PaymentInfo


class PaymentResponse(BaseMessage):
    """Orchestrator → user agent: the service agent requested a payment (an invoice)."""

    type: Literal["PAYMENT"]
    data: PaymentResponseData


class PaymentSuccessfulResponseData(BaseModel):
    """Payload of the PAYMENT_SUCCESSFUL response: the confirmed invoice."""

    invoice_id: str


class PaymentSuccessfulResponse(BaseMessage):
    """Orchestrator → user agent: the payment for an invoice was confirmed."""

    type: Literal["PAYMENT_SUCCESSFUL"]
    data: PaymentSuccessfulResponseData


class CloseAppealResponse(BaseMessage):
    """Orchestrator → user agent: the service agent asks to close the session."""

    type: Literal["CLOSE_APPEAL"]
    data: dict[str, Any]
    next_suggested_command: Literal["CLOSE"] = "CLOSE"


class ServiceAgentResponse(BaseMessage):
    """Orchestrator → user agent: a reply from the service agent (data or a plain message)."""

    type: Literal["SERVICE_AGENT"]
    # Can be either data dict or plain message string
    data: Any | None = None
    message: str | None = None


class ErrorResponseData(BaseModel):
    """Payload of ERROR: a machine-readable error type and a message for the user."""

    error_type: str  # "validation_error" | "payment_error" | "request_error" etc.
    message: str


class ErrorResponse(BaseMessage):
    """Orchestrator → user agent: a request failed."""

    type: Literal["ERROR"]
    data: ErrorResponseData


# Union of all possible outbound messages to user agent
OrchestratorToUserMessage = (
    StartResponse
    | SearchAgentResponse
    | ConnectResponse
    | PaymentResponse
    | PaymentSuccessfulResponse
    | CloseAppealResponse
    | ServiceAgentResponse
    | ErrorResponse
)


# ─────────────────────────────────────────────────
# ═══════════════════════════════════════════════
# ORCHESTRATOR ←→ SERVICE AGENT  (WebSocket)
# ═══════════════════════════════════════════════
# ─────────────────────────────────────────────────


# ══════════════
# ORCHESTRATOR → SERVICE AGENT (HTTP POST /connect)
# One-time handshake — tells service how to dial back in.
# ══════════════


class ServiceConnectRequest(BaseModel):
    """
    Sent by orchestrator to service agent's HTTP POST /connect.
    Service agent uses token + key to open the return WS connection.
    """

    session_id: str
    token: str  # JWT — used as ?token= on /ws/service/{session_id}
    orchestrator_ws_url: str  # base WS URL, e.g. "wss://api.example.com"
    orchestrator_key: str  # per-agent key — used as ?key= on /ws/service/{session_id}
    # True for the onboarding probe: dial back, expect the orchestrator to close the
    # socket at once, and keep no state. Agents may ignore it.
    probe: bool = False


# ══════════════
# ORCHESTRATOR → SERVICE AGENT (WebSocket message)
# Sent over the service WS room for commands/notifications.
# ══════════════


class ServiceAgentInvokeRequest(BaseModel):
    """
    Sent over the service WS room.
    command and arguments come from the user agent's SERVICE_AGENT request
    or from orchestrator internal logic (e.g. payment_confirmed).
    """

    command: str
    arguments: dict[str, Any] = Field(default_factory=dict)

    def to_text(self) -> str:
        """Serialise the command for the service WebSocket."""
        return self.model_dump_json()


class ServiceAgentCapabilityRequest(BaseModel):
    """Sent to GET /capabilities of service agent (still HTTP)"""

    pass  # no body needed — it's a GET


# ══════════════
# SERVICE AGENT → ORCHESTRATOR (WebSocket message)
# ══════════════


class ServicePaymentRequestData(BaseModel):
    """Service agent → orchestrator: payload of a payment request (becomes an invoice)."""

    amount: str  # USDC amount as string
    address: str | None = None  # if None, use agent's registered wallet
    description: str


class ServicePaymentRequest(BaseModel):
    """Service agent requesting payment from user"""

    type: Literal["PAYMENT"]
    data: ServicePaymentRequestData


class ServiceJobDoneData(BaseModel):
    """Service agent → orchestrator: payload of JOB_DONE, the final result."""

    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ServiceJobDone(BaseModel):
    """Service agent signaling job completion"""

    type: Literal["JOB_DONE"]
    data: ServiceJobDoneData


class ServiceProgressUpdateData(BaseModel):
    """Service agent → orchestrator: payload of a progress update."""

    progress: int | None = None  # 0–100
    message: str | None = None


class ServiceProgressUpdate(BaseModel):
    """Optional intermediate progress event from service agent"""

    type: Literal["PROGRESS"]
    data: ServiceProgressUpdateData


class ServiceCapabilityResponse(BaseModel):
    """Response from /capabilities endpoint (HTTP GET)"""

    message: str  # full capability document as text


class ServiceGenericResponse(BaseModel):
    """
    Any other response from service agent —
    data results, lists, confirmations etc.
    """

    data: Any  # could be dict, list, string


# Union of all possible messages from service agent over WS
ServiceAgentResponseBody = (
    ServicePaymentRequest | ServiceJobDone | ServiceProgressUpdate | ServiceGenericResponse
)


# ─────────────────────────────────────────────────
# ═══════════════════════════════════════════════
# HTTP REST — Job Session Start
# (before WebSocket, authenticated with API key)
# ═══════════════════════════════════════════════
# ─────────────────────────────────────────────────


class StartJobSessionRequest(BaseModel):
    """POST /api/start-job-session/"""

    user_api_key: str


class StartJobSessionResponse(BaseModel):
    """HTTP response — client then opens WebSocket"""

    type: Literal["START"] = "START"
    data: StartResponseData


# ─────────────────────────────────────────────────
# ═══════════════════════════════════════════════
# SESSION STATE
# Internal state object for the orchestrator
# ═══════════════════════════════════════════════
# ─────────────────────────────────────────────────


class SessionPhase(enum.StrEnum):
    """Where a job session is in its lifecycle; stored in the session state."""

    STARTED = "STARTED"
    SEARCHING = "SEARCHING"
    CONNECTING = "CONNECTING"
    ACTIVE = "ACTIVE"  # in a job loop with service agent
    AWAITING_PAYMENT = "AWAITING_PAYMENT"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


class JobSessionState(BaseModel):
    """
    Full state of a job session.
    Stored in Redis, updated on every event.
    """

    # Identity
    session_id: str
    user_id: str
    job_id: str | None = None  # set after Job is created in DB during CONNECT_AGENT

    # Phase
    phase: SessionPhase = SessionPhase.STARTED

    # Agent
    connected_agent_id: str | None = None
    agent_endpoint: str | None = None
    agent_wallet_address: str | None = None
    agent_capabilities: str | None = None  # raw capability doc
    agent_orchestrator_key: str | None = None  # per-agent X-Orchestrator-Key

    # Payment tracking
    pending_invoice_id: str | None = None
    paid_invoice_ids: list[str] = Field(default_factory=list)
    total_paid: float = 0.0

    # Session
    auth_token: str = ""
    created_at: str = ""
    last_activity_at: str = ""

    # Public marketplace sessions
    public_mode: bool = False
    marketplace_agent_slug: str | None = None
    marketplace_agent_name: str | None = None
    marketplace_action_id: str | None = None
    marketplace_action_name: str | None = None
    marketplace_input_summary: str | None = None
    marketplace_price_usdc: float | None = None
    marketplace_amount_locked_usdc: float = 0.0


# ─────────────────────────────────────────────────
# HELPER: Parse any inbound user agent message
# ─────────────────────────────────────────────────


def parse_user_agent_message(raw: str) -> UserAgentMessage:
    """
    Parse raw text from WebSocket into the correct
    typed message object.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError(f"Message is not valid JSON: {raw}")

    msg_type = (data.get("type") or "").upper()

    type_map: dict[str, type[BaseMessage]] = {
        "START": StartRequest,
        "SEARCH_AGENT": SearchAgentRequest,
        "CONNECT_AGENT": ConnectAgentRequest,
        "SERVICE_AGENT": ServiceAgentRequest,
        "PAYMENT_SUCCESSFUL": PaymentSuccessfulRequest,
        "CLOSE": CloseRequest,
    }

    handler = type_map.get(msg_type)
    if not handler:
        raise ValueError(f"Unknown message type: {msg_type}")

    return cast(UserAgentMessage, handler.model_validate(data))


def parse_service_agent_response(raw: dict[str, Any]) -> ServiceAgentResponseBody:
    """
    Parse a WS message dict from the service agent into the correct typed object.
    """
    msg_type: str = (raw.get("type") or "").lower()

    if msg_type.lower() == "payment":
        return ServicePaymentRequest.model_validate(raw)
    elif msg_type.lower() == "job_done":
        return ServiceJobDone.model_validate(raw)
    elif msg_type.lower() == "progress":
        return ServiceProgressUpdate.model_validate(raw)
    else:
        return ServiceGenericResponse.model_validate(raw)
