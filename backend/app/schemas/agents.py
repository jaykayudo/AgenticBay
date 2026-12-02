"""Request bodies for the agent routes, shared by the routes and AgentService."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from app.models.agents import AgentStatus


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class AgentActionInput(APIModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1)
    input_schema: dict[str, Any] = Field(default_factory=dict, alias="inputSchema")
    output_schema: dict[str, Any] = Field(default_factory=dict, alias="outputSchema")
    price_usdc: Decimal | None = Field(default=None, ge=0, alias="priceUsdc")


class PayoutAddressInput(APIModel):
    """An external payout address (generated in the browser or the owner's wallet)."""

    chain: str
    token: str = "USDC"
    address: str = Field(min_length=1, max_length=128)
    generated_in_browser: bool = Field(default=False, alias="generatedInBrowser")


class AgentSubmitRequest(APIModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(min_length=1)
    base_url: AnyHttpUrl = Field(alias="baseUrl")
    source_code_url: AnyHttpUrl | None = Field(default=None, alias="sourceCodeUrl")
    profile_image_url: AnyHttpUrl | None = Field(default=None, alias="profileImageUrl")
    profile_image_data: str | None = Field(default=None, alias="profileImageData")
    categories: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    pricing_summary: dict[str, Any] = Field(default_factory=dict, alias="pricingSummary")
    actions: list[AgentActionInput] = Field(default_factory=list)
    # Optional now; verify needs at least one READY (C-2)
    payout_addresses: list[PayoutAddressInput] = Field(
        default_factory=list, alias="payoutAddresses"
    )


class AgentUpdateRequest(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, min_length=1)
    base_url: AnyHttpUrl | None = Field(default=None, alias="baseUrl")
    source_code_url: AnyHttpUrl | None = Field(default=None, alias="sourceCodeUrl")
    profile_image_url: AnyHttpUrl | None = Field(default=None, alias="profileImageUrl")
    profile_image_data: str | None = Field(default=None, alias="profileImageData")
    categories: list[str] | None = None
    tags: list[str] | None = None
    pricing_summary: dict[str, Any] | None = Field(default=None, alias="pricingSummary")


class AgentValidateRequest(APIModel):
    base_url: AnyHttpUrl = Field(alias="baseUrl")


class AgentStatusUpdateRequest(APIModel):
    status: AgentStatus
