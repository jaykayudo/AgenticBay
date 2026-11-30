"""The session feed's event shapes (FE-05, D-86): one model per `kind`, published in
OpenAPI as a union discriminated on `kind`. JSON is camelCase; the web app's chat
cards (Phase 13) render these as they are."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

Side = Literal["user", "agent", "system"]
Tone = Literal["info", "success", "warning", "danger", "muted"]


class FeedModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class FeedPriceRange(FeedModel):
    min: str | None = None
    max: str | None = None
    token: str = "USDC"
    quoted: bool = False


class AgentSummary(FeedModel):
    id: str
    name: str
    avatar_url: str | None = None
    tier: str | None = None
    rating: str | None = None
    price_range: FeedPriceRange | None = None
    chains: list[str] = Field(default_factory=list)
    reason: str | None = None


class ConnectedAgent(AgentSummary):
    description: str = ""


class Funding(FeedModel):
    max_principal: str
    purpose: str


class ActionSummary(FeedModel):
    name: str
    description: str = ""
    price: str | None = None
    token: str = "USDC"
    funding: Funding | None = None


class FormValue(FeedModel):
    label: str
    value: str
    secret: bool = False
    by_agent: bool = False


class SpendLine(FeedModel):
    description: str
    amount: str
    link: str | None = None


# ── Data per kind ──────────────────────────────────────────────────────────────


class UserMessageData(FeedModel):
    text: str


class AgentMessageData(FeedModel):
    text: str
    level: Literal["info", "warning", "error"] = "info"


class AgentThinkingData(FeedModel):
    pass


class StepSentData(FeedModel):
    step: Literal["search", "connect", "service", "accept", "cancel", "dispute", "close"]
    label: str
    arguments: list[FormValue] = Field(default_factory=list)


class SearchResultsData(FeedModel):
    query: str
    results: list[AgentSummary]
    highlight_id: str | None = None


class AgentConnectedData(FeedModel):
    agent: ConnectedAgent
    actions: list[ActionSummary]
    selected_action: str | None = None


class ChainChoiceData(FeedModel):
    chains: list[str]
    selected: str | None = None


class AgentOutputData(FeedModel):
    message: str
    progress: float | None = None


class InputRequiredData(FeedModel):
    request_id: str
    message: str
    schema_: dict[str, Any] = Field(alias="schema")
    prefilled: dict[str, Any] = Field(default_factory=dict)
    # Fields the user agent filled in (shown locked, "Filled by your agent")
    filled_by_agent: list[str] = Field(default_factory=list)
    status: Literal["OPEN", "ANSWERED", "CANCELLED"] = "OPEN"


class InputsProvidedData(FeedModel):
    request_id: str
    values: list[FormValue]
    answered_by: Literal["AGENT", "USER"]


class InvoiceData(FeedModel):
    id: str
    job_id: str | None = None
    status: str
    chain: str
    token: str
    service_fee: str
    principal: str | None = None
    network_fee: str
    total: str
    received: str | None = None
    pay_to: str | None = None
    memo: str | None = None
    payment_uri: str | None = None
    expires_at: str | None = None
    refund_address: str | None = None
    refund_tx_hash: str | None = None
    explorer_tx: str | None = None
    payer: Literal["user", "agent"] = "user"
    phase: Literal[
        "idle",
        "paying_with_agent",
        "awaiting_approval",
        "wallet_confirm",
        "submitted",
        "verifying",
        "seen",
    ] = "idle"
    replaced_by: str | None = None


class PaymentConfirmationData(FeedModel):
    invoice_id: str
    amount: str
    token: str
    reason: str | None = None
    state: Literal["open", "approved", "declined"] = "open"


class PrincipalReleasedData(FeedModel):
    amount: str
    token: str
    agent_name: str
    network_fee: str
    tx_hash: str | None = None
    explorer_tx: str | None = None


class JobUpdateData(FeedModel):
    text: str
    tone: Tone = "info"
    status: str


class JobDoneData(FeedModel):
    message: str
    details: Any = None
    spend_report: list[SpendLine] = Field(default_factory=list)
    accept_by: str | None = None
    state: Literal["delivered", "accepted", "disputed"]


class ReviewPromptData(FeedModel):
    rating: int | None = None
    comment: str | None = None
    drafted: bool = False
    posted: bool = False


class UserPromptData(FeedModel):
    question: str
    choices: list[str] = Field(default_factory=list)
    input_type: str = "text"
    answer: str | None = None


class SessionRedirectData(FeedModel):
    href: str
    reason: str


class ErrorData(FeedModel):
    message: str


class SessionClosedData(FeedModel):
    reason: str


# ── Events ────────────────────────────────────────────────────────────────────


class _Event(FeedModel):
    seq: int
    at: str
    side: Side
    job_id: str | None = None
    job_label: str | None = None


class UserMessageEvent(_Event):
    kind: Literal["user_message"] = "user_message"
    data: UserMessageData


class AgentMessageEvent(_Event):
    kind: Literal["agent_message"] = "agent_message"
    data: AgentMessageData


class StepSentEvent(_Event):
    kind: Literal["step_sent"] = "step_sent"
    data: StepSentData


class SearchResultsEvent(_Event):
    kind: Literal["search_results"] = "search_results"
    data: SearchResultsData


class AgentConnectedEvent(_Event):
    kind: Literal["agent_connected"] = "agent_connected"
    data: AgentConnectedData


class ChainChoiceEvent(_Event):
    kind: Literal["chain_choice"] = "chain_choice"
    data: ChainChoiceData


class AgentOutputEvent(_Event):
    kind: Literal["agent_output"] = "agent_output"
    data: AgentOutputData


class InputRequiredEvent(_Event):
    kind: Literal["input_required"] = "input_required"
    data: InputRequiredData


class InputsProvidedEvent(_Event):
    kind: Literal["inputs_provided"] = "inputs_provided"
    data: InputsProvidedData


class InvoiceEvent(_Event):
    kind: Literal["invoice"] = "invoice"
    data: InvoiceData


class PaymentConfirmationEvent(_Event):
    kind: Literal["payment_confirmation"] = "payment_confirmation"
    data: PaymentConfirmationData


class PrincipalReleasedEvent(_Event):
    kind: Literal["principal_released"] = "principal_released"
    data: PrincipalReleasedData


class JobUpdateEvent(_Event):
    kind: Literal["job_update"] = "job_update"
    data: JobUpdateData


class JobDoneEvent(_Event):
    kind: Literal["job_done"] = "job_done"
    data: JobDoneData


class ReviewPromptEvent(_Event):
    kind: Literal["review_prompt"] = "review_prompt"
    data: ReviewPromptData


class UserPromptEvent(_Event):
    kind: Literal["user_prompt"] = "user_prompt"
    data: UserPromptData


class SessionRedirectEvent(_Event):
    kind: Literal["session_redirect"] = "session_redirect"
    data: SessionRedirectData


class ErrorEvent(_Event):
    kind: Literal["error"] = "error"
    data: ErrorData


class SessionClosedEvent(_Event):
    kind: Literal["session_closed"] = "session_closed"
    data: SessionClosedData


FeedEvent = Annotated[
    UserMessageEvent
    | AgentMessageEvent
    | StepSentEvent
    | SearchResultsEvent
    | AgentConnectedEvent
    | ChainChoiceEvent
    | AgentOutputEvent
    | InputRequiredEvent
    | InputsProvidedEvent
    | InvoiceEvent
    | PaymentConfirmationEvent
    | PrincipalReleasedEvent
    | JobUpdateEvent
    | JobDoneEvent
    | ReviewPromptEvent
    | UserPromptEvent
    | SessionRedirectEvent
    | ErrorEvent
    | SessionClosedEvent,
    Field(discriminator="kind"),
]


class FeedPage(FeedModel):
    items: list[FeedEvent]
    last_seq: int
