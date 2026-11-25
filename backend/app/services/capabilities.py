"""Capabilities document v2 (D-20, D-48, GAP-AGT-04/05, GAP-SDK-03).

`GET /capabilities` returns:

    {
      "schema_version": 2,
      "message": "What I do, for the user agent's LLM",
      "actions": [{
        "command": "summarize",
        "description": "Summarize a document",
        "input_schema": {...},
        "pricing": {"model": "FIXED", "amount": "2.50", "token": "USDC"},
        "accepted_payment": [{"chain": "SOLANA", "token": "USDC"}],
        "max_duration_minutes": 30,
        "funding": null
      }]
    }

- `pricing`: FIXED (the PAYMENT amount must equal `amount`, else PRICE_MISMATCH),
  QUOTED (no amount: the agent sets it in PAYMENT, and the invoice is the quote), or
  null for a free action.
- `accepted_payment` is required for a priced action and must be a subset of the
  chains the agent has payout addresses on.
- `funding` (Phase 10, D-47): `{"required": true, "max_principal": "500.00",
  "purpose": "purchase"}` lets the action take the user's money as a PRINCIPAL
  invoice line. Only an agent at LEVEL_2 or above may declare it, with
  `max_principal` ≤ its tier cap (`check_funding`, at verification). The cap is
  checked again on every invoice, so a demotion takes effect without the agent
  editing its capabilities; CONNECT therefore doesn't refuse a stale block.

It is checked at verification and again whenever the orchestrator refreshes it
(CONNECT); the listed actions and their pricing are stored on `agent_actions`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent, AgentAction, AgentTier
from app.payments.core.enums import Chain

DECIMAL = r"^(0|[1-9]\d*)(\.\d+)?$"

CAPABILITIES_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["schema_version", "message", "actions"],
    "properties": {
        "schema_version": {"const": 2},
        "message": {"type": "string", "minLength": 1},
        "actions": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["command", "description"],
                "additionalProperties": False,
                "properties": {
                    "command": {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_\-]{0,99}$"},
                    "description": {"type": "string", "minLength": 1},
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                    "pricing": {
                        "anyOf": [
                            {"type": "null"},
                            {
                                "type": "object",
                                "required": ["model", "token"],
                                "additionalProperties": False,
                                "properties": {
                                    "model": {"enum": ["FIXED", "QUOTED"]},
                                    "amount": {"type": "string", "pattern": DECIMAL},
                                    "token": {"const": "USDC"},
                                },
                            },
                        ]
                    },
                    "accepted_payment": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["chain", "token"],
                            "additionalProperties": False,
                            "properties": {
                                "chain": {"enum": [c.value for c in Chain]},
                                "token": {"const": "USDC"},
                            },
                        },
                    },
                    "max_duration_minutes": {"type": ["integer", "null"], "minimum": 1},
                    "funding": {
                        "anyOf": [
                            {"type": "null"},
                            {
                                "type": "object",
                                "required": ["required", "max_principal"],
                                "additionalProperties": False,
                                "properties": {
                                    "required": {"type": "boolean"},
                                    "max_principal": {"type": "string", "pattern": DECIMAL},
                                    "purpose": {"type": "string", "maxLength": 64},
                                },
                            },
                        ]
                    },
                },
            },
        },
    },
}

_VALIDATOR = Draft202012Validator(CAPABILITIES_SCHEMA)


class CapabilitiesError(ValueError):
    """The capabilities document isn't valid v2 (the message says what to fix)."""


@dataclass(frozen=True)
class ActionSpec:
    """One action from the document."""

    command: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    pricing: dict[str, Any] | None
    accepted_payment: list[dict[str, str]]
    max_duration_minutes: int | None
    funding: dict[str, Any] | None = None

    @property
    def max_principal(self) -> Decimal | None:
        """The action's declared principal ceiling, if it is funded."""
        return Decimal(self.funding["max_principal"]) if self.funding else None

    @property
    def chains(self) -> set[Chain]:
        """Chains the action accepts payment on."""
        return {Chain(entry["chain"]) for entry in self.accepted_payment}


@dataclass(frozen=True)
class Capabilities:
    """A validated v2 document."""

    message: str
    actions: list[ActionSpec]
    raw: dict[str, Any]


def parse_capabilities(document: Any) -> Capabilities:
    """Validate a v2 document; CapabilitiesError lists what's wrong."""
    if not isinstance(document, dict):
        raise CapabilitiesError("GET /capabilities must return a JSON object.")
    if document.get("schema_version") != 2:
        raise CapabilitiesError(
            'GET /capabilities must return capabilities v2 ("schema_version": 2) with '
            "priced actions; see the SDK's capabilities() helper."
        )
    for action in document.get("actions") or []:
        if isinstance(action, dict) and action.get("funding") == {}:
            action["funding"] = None  # an empty block means "not funded"
    errors = sorted(_VALIDATOR.iter_errors(document), key=lambda e: list(e.path))
    if errors:
        details = "; ".join(
            f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errors[:5]
        )
        raise CapabilitiesError(f"Invalid capabilities: {details}")
    actions = []
    seen: set[str] = set()
    for item in document["actions"]:
        command = item["command"]
        if command in seen:
            raise CapabilitiesError(f"Action {command!r} is listed twice.")
        seen.add(command)
        pricing = item.get("pricing")
        if pricing is not None:
            if pricing["model"] == "FIXED" and "amount" not in pricing:
                raise CapabilitiesError(f"Action {command!r}: a FIXED price needs an amount.")
            if pricing["model"] == "QUOTED" and "amount" in pricing:
                raise CapabilitiesError(
                    f"Action {command!r}: a QUOTED action sets its amount in PAYMENT, "
                    "not in capabilities."
                )
            if not item.get("accepted_payment"):
                raise CapabilitiesError(
                    f"Action {command!r}: a priced action must list accepted_payment."
                )
        actions.append(
            ActionSpec(
                command=command,
                description=item["description"],
                input_schema=item.get("input_schema") or {},
                output_schema=item.get("output_schema") or {},
                pricing=pricing,
                accepted_payment=list(item.get("accepted_payment") or []),
                max_duration_minutes=item.get("max_duration_minutes"),
                funding=_funding(command, item.get("funding"), pricing),
            )
        )
    return Capabilities(message=document["message"], actions=actions, raw=document)


def _funding(
    command: str, funding: dict[str, Any] | None, pricing: dict[str, Any] | None
) -> dict[str, Any] | None:
    if funding is None:
        return None
    if Decimal(funding["max_principal"]) <= 0:
        raise CapabilitiesError(f"Action {command!r}: funding.max_principal must be above 0.")
    if pricing is None:
        raise CapabilitiesError(
            f"Action {command!r}: a funded action needs a price and accepted_payment "
            "(the principal is paid on the same invoice as the service fee)."
        )
    return {
        "required": bool(funding["required"]),
        "max_principal": funding["max_principal"],
        "purpose": funding.get("purpose") or "",
    }


def check_funding(capabilities: Capabilities, tier: AgentTier, cap: Decimal) -> None:
    """Funded actions need tier LEVEL_2 or above and `max_principal` ≤ the tier cap."""
    for action in capabilities.actions:
        ceiling = action.max_principal
        if ceiling is None:
            continue
        if tier.level < 2:
            raise CapabilitiesError(
                f"Action {action.command!r} declares funding, but funded services need tier "
                f"LEVEL_2 or above (this agent is {tier.value}). Remove the funding block, or "
                "ask the platform to review the agent for LEVEL_2."
            )
        if ceiling > cap:
            raise CapabilitiesError(
                f"Action {action.command!r}: funding.max_principal {ceiling:f} is above this "
                f"agent's {tier.value} cap of {cap.normalize():f} USDC."
            )


def check_accepted_payment(capabilities: Capabilities, payout_chains: set[Chain]) -> None:
    """Every accepted chain must have one of the agent's payout addresses (D-45)."""
    for action in capabilities.actions:
        missing = action.chains - payout_chains
        if missing:
            names = ", ".join(sorted(c.value for c in missing))
            raise CapabilitiesError(
                f"Action {action.command!r} accepts payment on {names}, but the agent has no "
                "payout address there. Add one, or remove the chain from accepted_payment."
            )


async def sync_actions(db: AsyncSession, agent: Agent, capabilities: Capabilities) -> None:
    """Store the document's actions on `agent_actions` (pricing and accepted chains).

    Actions the document no longer lists are deactivated, not deleted (jobs refer
    to them).
    """
    rows = {
        row.name: row
        for row in await db.scalars(select(AgentAction).where(AgentAction.agent_id == agent.id))
    }
    listed = set()
    for spec in capabilities.actions:
        listed.add(spec.command)
        row = rows.get(spec.command)
        if row is None:
            row = AgentAction(agent_id=agent.id, name=spec.command)
            db.add(row)
        row.description = spec.description
        row.input_schema = spec.input_schema
        row.output_schema = spec.output_schema
        row.pricing = spec.pricing
        row.accepted_payment = spec.accepted_payment
        row.max_duration_minutes = spec.max_duration_minutes
        row.funding = spec.funding
        row.price = (
            Decimal(spec.pricing["amount"])
            if spec.pricing and spec.pricing["model"] == "FIXED"
            else None
        )
        row.is_active = True
    for name, row in rows.items():
        if name not in listed:
            row.is_active = False
    agent.capabilities_cache = capabilities.raw
    await db.flush()


def price_range(actions: list[AgentAction]) -> dict[str, Any] | None:
    """{"min", "max", "token", "quoted"} over active priced actions (for search)."""
    fixed = [
        Decimal(a.pricing["amount"])
        for a in actions
        if a.is_active and a.pricing and a.pricing.get("model") == "FIXED"
    ]
    quoted = any(a.is_active and a.pricing and a.pricing.get("model") == "QUOTED" for a in actions)
    if not fixed and not quoted:
        return None
    return {
        "min": str(min(fixed)) if fixed else None,
        "max": str(max(fixed)) if fixed else None,
        "token": "USDC",
        "quoted": quoted,
    }


__all__ = [
    "CAPABILITIES_SCHEMA",
    "ActionSpec",
    "Capabilities",
    "CapabilitiesError",
    "check_accepted_payment",
    "check_funding",
    "parse_capabilities",
    "price_range",
    "sync_actions",
]
