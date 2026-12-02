# schemas/messages.py
from __future__ import annotations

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


class CloseRequest(BaseMessage):
    """User agent → orchestrator: close the session. Never pays out (GAP-ORC-03)."""

    type: Literal["CLOSE"]
    data: dict[str, Any] | None = None


class JobRef(BaseModel):
    """Payload naming one job."""

    job_id: str


class AcceptRequest(BaseMessage):
    """User agent → orchestrator: accept a delivered job (D-23); the payout may go."""

    type: Literal["ACCEPT"]
    data: JobRef


class CancelRequestData(JobRef):
    """Payload of CANCEL: the job, and the user's reason if they gave one (FE-09)."""

    reason: str | None = Field(default=None, max_length=500)


class CancelRequest(BaseMessage):
    """User agent → orchestrator: cancel a job that isn't delivered yet (D-52)."""

    type: Literal["CANCEL"]
    data: CancelRequestData


class DisputeRequestData(BaseModel):
    """Payload of DISPUTE: which job, why, and any evidence (message seqs, links)."""

    job_id: str
    reason: Literal["NOT_DELIVERED", "WRONG_RESULT", "POOR_QUALITY", "OTHER"]
    description: str = Field(min_length=1, max_length=4000)
    evidence: dict[str, Any] = Field(default_factory=dict)


class DisputeRequest(BaseMessage):
    """User agent → orchestrator: dispute a delivered job inside the acceptance window."""

    type: Literal["DISPUTE"]
    data: DisputeRequestData


class ProvideInputData(BaseModel):
    """Payload of PROVIDE_INPUT: the user agent's values for an INPUT_REQUIRED form."""

    request_id: str = Field(min_length=1, max_length=100)
    values: dict[str, Any] = Field(default_factory=dict)
    # True when it has every required value and wants them sent without asking
    final: bool = False


class ProvideInputRequest(BaseMessage):
    """User agent → orchestrator: fill (part of) an agent's form (FE-06)."""

    type: Literal["PROVIDE_INPUT"]
    data: ProvideInputData


# Union of all possible inbound messages from user agent
UserAgentMessage = (
    SearchAgentRequest
    | ConnectAgentRequest
    | ServiceAgentRequest
    | CloseRequest
    | AcceptRequest
    | CancelRequest
    | DisputeRequest
    | ProvideInputRequest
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
    payable_chains: list[str] = Field(default_factory=list)
    # {"min", "max", "token", "quoted"} over the agent's priced actions (GAP-SRCH-02)
    price_range: dict[str, Any] | None = None
    # Funded services (D-47): the agent's tier, whether an action takes principal,
    # and the most principal one job may take (USDC; None below LEVEL_2)
    tier: str = "LEVEL_1"
    funded: bool = False
    principal_cap: str | None = None


class SearchAgentResponseData(BaseModel):
    """Payload of the SEARCH_AGENT response: matching agents, best first."""

    agents: list[AgentSearchResult]
    next_suggested_command: Literal["CONNECT_AGENT"] = "CONNECT_AGENT"


class SearchAgentResponse(BaseMessage):
    """Orchestrator → user agent: search results."""

    type: Literal["SEARCH_AGENT"]
    data: SearchAgentResponseData


class ConnectResponseData(BaseModel):
    """Payload of the CONNECT response: the agent's capability document and listed actions."""

    agent_id: str
    capabilities: str  # raw capability document text
    # Listed actions: name, description, input_schema, pricing, accepted_payment
    actions: list[dict[str, Any]] = Field(default_factory=list)
    payable_chains: list[str] = Field(default_factory=list)
    # {"chains", "actions", "selected"}: what the user may choose (C-1)
    payment_options: dict[str, Any] = Field(default_factory=dict)
    next_suggested_command: Literal["SERVICE_AGENT"] = "SERVICE_AGENT"


class ConnectResponse(BaseMessage):
    """Orchestrator → user agent: the service agent is connected."""

    type: Literal["CONNECT"]
    data: ConnectResponseData


class DepositTargetInfo(BaseModel):
    """Where to send the payment: the escrow address, and on shared accounts the memo
    or muxed id (`to_ref`) that identifies the invoice."""

    address: str
    to_ref: str | None = None


class PaymentRequiredData(BaseModel):
    """Payload of PAYMENT_REQUIRED (protocol v2): an invoice to pay. Amounts are
    decimal strings in the token's units (GAP-ORC-13)."""

    invoice_id: str
    job_id: str
    chain: str
    token: str
    total: str
    items: list[dict[str, Any]]
    network_fee: str
    deposit_target: DepositTargetInfo
    payment_uri: str
    expires_at: str
    description: str | None = None
    breakdown: dict[str, Any] | None = None


class PaymentRequiredResponse(BaseMessage):
    """Orchestrator → user agent: the service agent asked for payment; an invoice exists."""

    type: Literal["PAYMENT_REQUIRED"]
    data: PaymentRequiredData


class InvoiceRef(BaseModel):
    """Payload naming an invoice and its job."""

    invoice_id: str
    job_id: str | None = None


class PaymentConfirmedResponse(BaseMessage):
    """Orchestrator → user agent and service agent: the invoice is PAID (from the
    matcher, never an LLM: GAP-ORC-11). The agent starts work."""

    type: Literal["PAYMENT_CONFIRMED"]
    data: InvoiceRef


class InvoiceExpiredResponse(BaseMessage):
    """Orchestrator → user agent and service agent: the invoice expired unpaid."""

    type: Literal["INVOICE_EXPIRED"]
    data: InvoiceRef


class InvoicePartiallyPaidData(BaseModel):
    """Payload of INVOICE_PARTIALLY_PAID: what arrived, what is still due, and until
    when (a partial payment extends the invoice)."""

    invoice_id: str
    received: str
    remaining: str
    token: str
    expires_at: str | None = None


class InvoicePartiallyPaidResponse(BaseMessage):
    """Orchestrator → user agent: part of the invoice arrived (GAP-ORC-08)."""

    type: Literal["INVOICE_PARTIALLY_PAID"]
    data: InvoicePartiallyPaidData


class InvoiceUpdateData(BaseModel):
    """Payload of INVOICE_UPDATE (provisional; the card is designed in Phase 13)."""

    invoice: dict[str, Any]
    # What's still due, ready for a wallet or QR code; None once nothing is due
    payment_request: dict[str, Any] | None = None
    provisional: bool = True


class InvoiceUpdateResponse(BaseMessage):
    """Orchestrator → user agent: an invoice changed after a final deposit (partly paid,
    paid); the chat's invoice card shows the new state."""

    type: Literal["INVOICE_UPDATE"]
    data: InvoiceUpdateData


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
# Also sent to the user agent (built directly as {"type", "data"}):
#   JOB_UPDATE {jobId, seq, status, …}   a job changed (created, paid, cancelled, failed, accepted)
#   JOB_DONE {job_id, message, details, accept_deadline}   delivered; ACCEPT or DISPUTE next
#   SESSION_CLOSED {reason}
OrchestratorToUserMessage = (
    SearchAgentResponse
    | ConnectResponse
    | PaymentRequiredResponse
    | PaymentConfirmedResponse
    | InvoiceExpiredResponse
    | InvoicePartiallyPaidResponse
    | InvoiceUpdateResponse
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
    Sent by orchestrator to service agent's HTTP POST /connect, signed with the
    agent's orchestrator key (X-Agentic-Timestamp / X-Agentic-Signature).
    The agent opens `ws_url` (the token is single use and valid five minutes).
    """

    session_id: str
    token: str  # single-use service-ws JWT — used as ?token= on /ws/service/{session_id}
    orchestrator_ws_url: str  # base WS URL, e.g. "wss://api.example.com"
    ws_url: str = ""  # the full URL to open: {orchestrator_ws_url}/ws/service/{id}?token=…
    # Where to get a fresh token after a dropped connection (signed POST, see SDK)
    reconnect_url: str = ""
    # The agent's marketplace id (it signs reconnect requests with it); empty for probes
    agent_id: str = ""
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

    Protocol notices go the other way as {"type", "data"}: CANCEL {job_id, reason?},
    PAYMENT_CONFIRMED {invoice_id, job_id} (start work), PRINCIPAL_RELEASED
    {invoice_id, job_id, amount, principal, network_fee, tx_hash, ...} (a funded
    job's principal reached the payout address: funded work may start),
    INVOICE_EXPIRED {invoice_id, job_id}, JOB_ACCEPTED {job_id}, DISPUTE_OPENED {job_id,
    dispute_id, reason, description}, SESSION_CLOSED {reason}, and ERROR
    {error_type, message} (for example PRICE_MISMATCH or CHAIN_NOT_ACCEPTED).
    """

    command: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    job_id: str | None = None

    def to_text(self) -> str:
        """Serialise the command for the service WebSocket."""
        return self.model_dump_json()


class ServiceAgentCapabilityRequest(BaseModel):
    """Sent to GET /capabilities of service agent (still HTTP)"""

    pass  # no body needed — it's a GET


# ══════════════
# SERVICE AGENT → ORCHESTRATOR (WebSocket message)
# ══════════════


class PaymentItemData(BaseModel):
    """One invoice line: SERVICE_FEE (held until acceptance) or PRINCIPAL (a funded
    action's money for the job, released to the agent as soon as it is paid)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["SERVICE_FEE", "PRINCIPAL"] = "SERVICE_FEE"
    amount: str = Field(pattern=r"^(0|[1-9]\d*)(\.\d+)?$")  # decimal string, e.g. "2.50"
    token: str = "USDC"


class ServicePaymentRequestData(BaseModel):
    """Service agent → orchestrator: PAYMENT v2 (becomes an invoice).

    The chain is the session's payment chain. There is no `address`: payouts
    always go to the agent's registered payout address (GAP-ORC-16). A FIXED
    action's amount must equal its declared price (PRICE_MISMATCH otherwise); a
    QUOTED action sets the amount here, with an optional `breakdown` (D-48).
    """

    model_config = ConfigDict(extra="forbid")

    action: str | None = None  # defaults to the job's action
    items: list[PaymentItemData] = Field(min_length=1)
    breakdown: dict[str, Any] | None = None
    description: str = Field(default="", max_length=2000)


class ServicePaymentRequest(BaseModel):
    """Service agent requesting payment from user"""

    type: Literal["PAYMENT"]
    data: ServicePaymentRequestData


class SpendItem(BaseModel):
    """One thing a funded job spent principal on."""

    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=500)
    amount: str = Field(pattern=r"^(0|[1-9]\d*)(\.\d+)?$")  # decimal string, USDC
    tx_hash: str | None = Field(default=None, max_length=200)
    receipt_url: str | None = Field(default=None, max_length=2000)


class SpendReport(BaseModel):
    """Optional on a funded job's JOB_DONE: where the principal went (shown to the
    user, and to admins in a dispute)."""

    model_config = ConfigDict(extra="forbid")

    items: list[SpendItem] = Field(default_factory=list, max_length=100)


class ServiceJobDoneData(BaseModel):
    """Service agent → orchestrator: payload of JOB_DONE, the final result."""

    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    job_id: str | None = None
    spend_report: SpendReport | None = None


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


class ServiceFailedData(BaseModel):
    """Service agent → orchestrator: payload of FAILED."""

    reason: str = Field(min_length=1, max_length=2000)
    job_id: str | None = None


class ServiceFailed(BaseModel):
    """Service agent reports the job failed; the service fee is refunded."""

    type: Literal["FAILED"]
    data: ServiceFailedData


class ServiceCancelAckData(BaseModel):
    """Service agent → orchestrator: payload of CANCEL_ACK."""

    job_id: str


class ServiceCancelAck(BaseModel):
    """Service agent confirms a CANCEL; in time, the service fee is refunded."""

    type: Literal["CANCEL_ACK"]
    data: ServiceCancelAckData


class ServiceDisputeResponseData(BaseModel):
    """Service agent → orchestrator: its one reply to a dispute."""

    dispute_id: str
    text: str = Field(min_length=1, max_length=4000)


class ServiceDisputeResponse(BaseModel):
    """Service agent answers DISPUTE_OPENED (once)."""

    type: Literal["DISPUTE_RESPONSE"]
    data: ServiceDisputeResponseData


class ServiceInputRequiredData(BaseModel):
    """Service agent → orchestrator: payload of INPUT_REQUIRED (protocol v2.1, FE-06)."""

    request_id: str | None = Field(default=None, max_length=100)
    job_id: str | None = None
    message: str = Field(min_length=1, max_length=2000)
    fields: dict[str, Any]


class ServiceInputRequired(BaseModel):
    """Service agent asks the user for details mid-job (a JSON Schema form)."""

    type: Literal["INPUT_REQUIRED"]
    data: ServiceInputRequiredData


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
    ServicePaymentRequest
    | ServiceJobDone
    | ServiceProgressUpdate
    | ServiceFailed
    | ServiceCancelAck
    | ServiceDisputeResponse
    | ServiceInputRequired
    | ServiceGenericResponse
)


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
        "SEARCH_AGENT": SearchAgentRequest,
        "CONNECT_AGENT": ConnectAgentRequest,
        "SERVICE_AGENT": ServiceAgentRequest,
        "CLOSE": CloseRequest,
        "ACCEPT": AcceptRequest,
        "CANCEL": CancelRequest,
        "DISPUTE": DisputeRequest,
        "PROVIDE_INPUT": ProvideInputRequest,
    }

    handler = type_map.get(msg_type)
    if not handler:
        raise ValueError(f"Unknown message type: {msg_type}")

    return cast(UserAgentMessage, handler.model_validate(data))


def parse_service_agent_response(raw: dict[str, Any]) -> ServiceAgentResponseBody:
    """
    Parse a WS message dict from the service agent into the correct typed object.
    """
    msg_type: str = str(raw.get("type") or "").upper()
    typed: dict[str, type[BaseModel]] = {
        "PAYMENT": ServicePaymentRequest,
        "JOB_DONE": ServiceJobDone,
        "PROGRESS": ServiceProgressUpdate,
        "FAILED": ServiceFailed,
        "CANCEL_ACK": ServiceCancelAck,
        "DISPUTE_RESPONSE": ServiceDisputeResponse,
        "INPUT_REQUIRED": ServiceInputRequired,
    }
    model = typed.get(msg_type)
    if model is None:
        return ServiceGenericResponse.model_validate(raw)
    return cast(ServiceAgentResponseBody, model.model_validate({**raw, "type": msg_type}))
