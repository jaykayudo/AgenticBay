"""The funded buy_dataset action: invoice with principal, then wait for the release."""

import asyncio
import importlib

import pytest

from src import command_handlers
from src.agentic_protocol import FundingGate, funding, job_done, payment, top_up
from src.session_manager import SessionManager


@pytest.fixture()
def funded(monkeypatch):
    monkeypatch.setattr(command_handlers.settings, "FUNDED_ACTIONS", True)
    mgr = SessionManager()
    mgr.create("sess-1")
    return mgr


def released(job_id="job-1", amount="24.99"):
    return {
        "type": "PRINCIPAL_RELEASED",
        "data": {"job_id": job_id, "invoice_id": "inv-1", "amount": amount, "token": "USDC"},
    }


def test_sdk_helpers_build_funded_messages():
    assert funding("50.00", "purchase") == {
        "required": True,
        "max_principal": "50.00",
        "purpose": "purchase",
    }
    items = payment("0.5", principal="25")["data"]["items"]
    assert items == [
        {"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"},
        {"kind": "PRINCIPAL", "amount": "25", "token": "USDC"},
    ]
    assert top_up("10")["data"]["items"] == [{"kind": "PRINCIPAL", "amount": "10", "token": "USDC"}]
    done = job_done("ok", spend_report=[{"description": "x", "amount": "1"}])
    assert done["data"]["spend_report"] == {"items": [{"description": "x", "amount": "1"}]}


@pytest.mark.asyncio
async def test_buy_dataset_asks_for_fee_and_principal(funded):
    result = await command_handlers.handle_command(
        "sess-1", "buy_dataset", {"dataset": "EU volumes", "budget": "25.00"}, funded
    )

    assert result["type"] == "PAYMENT"
    kinds = {i["kind"]: i["amount"] for i in result["data"]["items"]}
    assert kinds == {"SERVICE_FEE": "0.5", "PRINCIPAL": "25"}
    assert funded.get("sess-1").pending_purchase == {"dataset": "EU volumes", "budget": "25"}


@pytest.mark.asyncio
async def test_budget_above_max_principal_is_refused(funded):
    result = await command_handlers.handle_command(
        "sess-1", "buy_dataset", {"dataset": "EU volumes", "budget": "500"}, funded
    )

    assert result["type"] == "ERROR"
    assert "at most" in result["data"]["message"]


@pytest.mark.asyncio
async def test_purchase_waits_for_principal_released(funded):
    await command_handlers.handle_command(
        "sess-1", "buy_dataset", {"dataset": "EU volumes", "budget": "25.00"}, funded
    )
    state = funded.get("sess-1")
    work = asyncio.create_task(
        command_handlers.handle_command(
            "sess-1", "payment_confirmed", {"invoice_id": "inv-1", "job_id": "job-1"}, funded
        )
    )
    await asyncio.sleep(0.05)
    assert not work.done(), "nothing is bought before the principal arrives"

    assert state.funding.on_notice(released())
    result = await asyncio.wait_for(work, 1)

    assert result["type"] == "JOB_DONE"
    assert result["data"]["details"]["spent"] == "24.99"
    assert result["data"]["spend_report"]["items"][0]["amount"] == "24.99"
    assert state.pending_purchase is None


@pytest.mark.asyncio
async def test_gate_adds_up_top_ups():
    gate = FundingGate()
    gate.on_notice(released(amount="10"))
    gate.on_notice(released(amount="4.5"))

    assert gate.total("job-1") == "14.5"
    assert (await gate.wait("job-1"))["amount"] == "10"
    assert not gate.on_notice({"type": "PAYMENT_CONFIRMED", "data": {}})


def test_buy_dataset_is_listed_only_when_enabled(monkeypatch):
    from src import capabilities

    assert [a["command"] for a in capabilities.CAPABILITIES["actions"]] == ["research_topic"]
    monkeypatch.setattr(capabilities.settings, "FUNDED_ACTIONS", True)
    reloaded = importlib.reload(capabilities)
    try:
        funded_action = reloaded.CAPABILITIES["actions"][1]
        assert funded_action["command"] == "buy_dataset"
        assert funded_action["funding"]["max_principal"] == "50.00"
        assert "PRINCIPAL_RELEASED" in reloaded.CAPABILITIES["message"]
    finally:
        monkeypatch.setattr(capabilities.settings, "FUNDED_ACTIONS", False)
        importlib.reload(capabilities)
