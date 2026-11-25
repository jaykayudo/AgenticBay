"""Payment messages in the platform user agent (protocol v2, Phase 7).

The user pays from their own wallet; the orchestrator confirms the payment when
the deposit arrives. The user agent shows each payment message to the user and
tells the LLM; it never reports a payment itself.
"""

from typing import Any

import pytest

from app.agents.user_agent.types import AgentState
from tests.test_user_agent.conftest import _llm_response, build_agent, user_texts
from tests.test_user_agent.test_happy_path import PAYMENT_REQUIRED

_DONE = _llm_response(["Noted."], stop_reason="end_turn")


async def _context_after(message: dict[str, Any]) -> tuple[str, list[dict[str, Any]], Any]:
    agent, user_ws, orch = build_agent([_DONE])
    await agent.handle_orchestrator_message(message)
    text = " ".join(user_texts(await agent.memory.get_messages_for_llm()))
    return text, user_ws.messages, (agent, orch)


@pytest.mark.asyncio
async def test_payment_required_shows_the_invoice_and_explains_how_to_pay() -> None:
    text, shown, (agent, orch) = await _context_after(PAYMENT_REQUIRED)

    assert shown[0] == PAYMENT_REQUIRED, "the card goes to the user as is"
    assert "0.5 USDC on ARC" in text and "0xABC" in text
    assert "confirmed automatically" in text
    assert agent.state == AgentState.AWAITING_USER
    assert orch.sent == [], "nothing is reported to the orchestrator"


@pytest.mark.asyncio
async def test_a_reference_is_part_of_the_instructions() -> None:
    message = {
        "type": "PAYMENT_REQUIRED",
        "data": {
            **PAYMENT_REQUIRED["data"],
            "chain": "STELLAR",
            "deposit_target": {"address": "GA", "to_ref": "42"},
        },
    }
    text, _, _ = await _context_after(message)
    assert "memo/reference 42" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            {"type": "PAYMENT_CONFIRMED", "data": {"invoice_id": "inv-1", "job_id": "job-1"}},
            "arrived",
        ),
        (
            {
                "type": "INVOICE_PARTIALLY_PAID",
                "data": {
                    "invoice_id": "inv-1",
                    "received": "0.2",
                    "remaining": "0.3",
                    "token": "USDC",
                },
            },
            "0.3 USDC is still due",
        ),
        (
            {"type": "INVOICE_EXPIRED", "data": {"invoice_id": "inv-1", "job_id": "job-1"}},
            "expired",
        ),
        (
            {"type": "PAYMENT_CHAIN_REQUIRED", "data": {"chains": ["ARC", "SOLANA"]}},
            "choose_payment_chain",
        ),
    ],
)
async def test_payment_updates_reach_the_user_and_the_llm(
    message: dict[str, Any], expected: str
) -> None:
    text, shown, _ = await _context_after(message)
    assert shown[0]["type"] == message["type"]
    assert expected in text


def test_the_old_payment_tools_are_gone() -> None:
    agent, _, _ = build_agent([])
    assert "report_payment" not in agent.tools
    assert "request_payment_confirmation" not in agent.tools
    assert "choose_payment_chain" in agent.tools


@pytest.mark.asyncio
async def test_an_invoice_update_is_shown_without_a_model_turn() -> None:
    update = {
        "type": "INVOICE_UPDATE",
        "data": {
            "invoice": {"invoiceId": "inv-1", "status": "PARTIALLY_PAID"},
            "provisional": True,
        },
    }
    agent, user_ws, _ = build_agent([])

    await agent.handle_orchestrator_message(update)

    assert user_ws.messages == [update]
    assert user_texts(await agent.memory.get_messages_for_llm()) == []
