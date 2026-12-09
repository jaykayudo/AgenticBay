"""The commands: checks before payment, delivery after it, FAILED on data errors."""

from __future__ import annotations

from typing import Any

import pytest

import src.command_handlers as handlers
from src.agentic_protocol import InputGate
from src.cmc import CmcError
from src.command_handlers import handle_command
from src.session_manager import SessionManager

SOLANA = {"id": 5426, "name": "Solana", "symbol": "SOL", "slug": "solana", "rank": 7}
WRAPPED = {"id": 16116, "name": "Wrapped Solana", "symbol": "SOL", "slug": "wrapped-solana", "rank": 7611}


class FakeCmc:
    def __init__(self, *, fail: bool = False, map_fails: bool = False) -> None:
        self.fail, self.map_fails = fail, map_fails
        self.quoted: list[int] = []

    def _check(self) -> None:
        if self.fail:
            raise CmcError("CoinMarketCap error 1022: limit", "1022")

    async def coin_map(self) -> list[dict[str, Any]]:
        if self.map_fails:
            raise CmcError("CoinMarketCap error 500: busy", "500")
        return [SOLANA, WRAPPED]

    async def listings(self, top: int) -> list[dict[str, Any]]:
        self._check()
        return [{"symbol": "BTC", "price_usd": 91000}][:top]

    async def global_metrics(self) -> dict[str, Any]:
        self._check()
        return {"total_market_cap_usd": 1.7e12, "last_updated": "2026-12-09T20:30:00.000Z"}

    async def fear_and_greed(self) -> dict[str, Any]:
        self._check()
        return {"value": 5, "classification": "Extreme fear"}

    async def quote(self, coin_id: int) -> dict[str, Any]:
        self._check()
        self.quoted.append(coin_id)
        coin = SOLANA if coin_id == 5426 else WRAPPED
        return {**coin, "price_usd": 61.15, "last_updated": "2026-12-09T20:32:05.000Z"}


class FakeWS:
    """The socket client's parts coin_brief uses; answers the form with `pick`."""

    def __init__(self, pick: str | None) -> None:
        self.inputs = InputGate()
        self.sent: list[dict[str, Any]] = []
        self.pick = pick

    async def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        if message["type"] == "INPUT_REQUIRED":
            request_id = message["data"]["request_id"]
            if self.pick is None:
                notice = {"type": "INPUT_CANCELLED", "data": {"request_id": request_id, "reason": "job ended"}}
            else:
                notice = {"type": "INPUT_PROVIDED", "data": {"request_id": request_id, "values": {"coin": self.pick}}}
            self.inputs.on_notice(notice)


@pytest.fixture()
def mgr():
    m = SessionManager()
    m.create("s-1")
    return m


@pytest.fixture()
def fake_cmc(monkeypatch):
    fake = FakeCmc()
    monkeypatch.setattr(handlers, "cmc", fake)
    return fake


@pytest.fixture()
def analysis(monkeypatch):
    calls: list[dict[str, Any]] = []

    async def fake_write(task: str, figures: dict[str, Any], *, focus: str | None = None) -> str:
        calls.append({"task": task, "figures": figures, "focus": focus})
        return "## Market trend\nCalm."

    monkeypatch.setattr(handlers, "write_analysis", fake_write)
    return calls


async def pay(mgr, invoice: str = "inv-1", job: str = "job-1") -> dict[str, Any]:
    return await handle_command("s-1", "payment_confirmed", {"invoice_id": invoice, "job_id": job}, mgr)


@pytest.mark.asyncio
async def test_unknown_command_returns_error(mgr):
    result = await handle_command("s-1", "buy_bitcoin", {}, mgr)
    assert result["type"] == "ERROR" and "Unknown command" in result["data"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"top": 3}, {"top": 21}, {"top": "many"}, {"focus": "x" * 201}])
async def test_bad_market_report_arguments_are_rejected_before_payment(mgr, args):
    result = await handle_command("s-1", "market_report", args, mgr)
    assert result["type"] == "ERROR"
    assert mgr.get("s-1").pending is None


@pytest.mark.asyncio
async def test_a_market_report_is_charged_then_delivered_with_the_attribution(mgr, fake_cmc, analysis):
    asked = await handle_command("s-1", "market_report", {"top": 5, "focus": "Solana"}, mgr)
    assert asked["type"] == "PAYMENT"
    assert asked["data"]["items"][0]["amount"] == "0.5"

    done = await pay(mgr)

    assert done["type"] == "JOB_DONE"
    details = done["data"]["details"]
    assert details["analysis"].endswith("Data provided by CoinMarketCap.com · figures as of 2026-12-09 20:30 UTC")
    assert details["invoice_id"] == "inv-1" and details["top"] == 5
    assert analysis[0]["focus"] == "Solana"
    assert set(analysis[0]["figures"]) == {"global", "fear_and_greed", "top_coins"}
    assert mgr.get("s-1").pending is None and not mgr.get("s-1").paid


@pytest.mark.asyncio
async def test_a_coinmarketcap_failure_after_payment_answers_failed(mgr, fake_cmc, analysis):
    await handle_command("s-1", "market_report", {}, mgr)
    fake_cmc.fail = True

    result = await pay(mgr)

    assert result["type"] == "FAILED"
    assert "refunded" in result["data"]["reason"] and result["data"]["job_id"] == "job-1"
    assert analysis == [], "no analysis without figures"


@pytest.mark.asyncio
async def test_an_analysis_failure_answers_failed(mgr, fake_cmc, monkeypatch):
    async def refuse(*_: Any, **__: Any) -> str:
        raise handlers.AnalysisError("The model declined to write this analysis.")

    monkeypatch.setattr(handlers, "write_analysis", refuse)
    await handle_command("s-1", "coin_brief", {"coin": "Solana"}, mgr)

    assert (await pay(mgr))["type"] == "FAILED"


@pytest.mark.asyncio
async def test_an_unknown_coin_is_rejected_before_payment(mgr, fake_cmc):
    result = await handle_command("s-1", "coin_brief", {"coin": "Dogwifcat"}, mgr)
    assert result["type"] == "ERROR" and "couldn't find" in result["data"]["message"]


@pytest.mark.asyncio
async def test_no_charge_when_coinmarketcap_is_down_before_payment(mgr, monkeypatch):
    monkeypatch.setattr(handlers, "cmc", FakeCmc(map_fails=True))
    result = await handle_command("s-1", "coin_brief", {"coin": "SOL"}, mgr)
    assert result["type"] == "ERROR" and "nothing was charged" in result["data"]["message"]


@pytest.mark.asyncio
async def test_an_exact_name_needs_no_question(mgr, fake_cmc, analysis):
    asked = await handle_command("s-1", "coin_brief", {"coin": "Solana"}, mgr)
    assert asked["type"] == "PAYMENT" and asked["data"]["items"][0]["amount"] == "0.3"

    done = await pay(mgr)

    assert done["type"] == "JOB_DONE" and fake_cmc.quoted == [5426]
    assert done["data"]["details"]["coin"] == {"name": "Solana", "symbol": "SOL", "rank": 7}


@pytest.mark.asyncio
async def test_an_ambiguous_symbol_asks_which_coin_after_payment(mgr, fake_cmc, analysis):
    state = mgr.get("s-1")
    state.orchestrator_ws = FakeWS(pick="Wrapped Solana (SOL, rank 7611)")
    await handle_command("s-1", "coin_brief", {"coin": "SOL"}, mgr)

    done = await pay(mgr)

    ask = state.orchestrator_ws.sent[0]
    assert ask["type"] == "INPUT_REQUIRED" and ask["data"]["job_id"] == "job-1"
    choice = ask["data"]["fields"]["properties"]["coin"]
    assert choice["enum"] == ["Solana (SOL, rank 7)", "Wrapped Solana (SOL, rank 7611)"]
    assert choice["default"] == "Solana (SOL, rank 7)"
    assert done["type"] == "JOB_DONE" and fake_cmc.quoted == [16116]


@pytest.mark.asyncio
async def test_a_cancelled_question_stops_without_delivering(mgr, fake_cmc, analysis):
    state = mgr.get("s-1")
    state.orchestrator_ws = FakeWS(pick=None)
    await handle_command("s-1", "coin_brief", {"coin": "SOL"}, mgr)

    result = await pay(mgr)

    assert result["type"] == "PROGRESS" and fake_cmc.quoted == []


@pytest.mark.asyncio
async def test_payment_without_a_pending_request_waits_for_the_command(mgr):
    result = await pay(mgr, invoice="inv-9")
    assert result["type"] == "PROGRESS" and mgr.get("s-1").paid_invoice_ids == ["inv-9"]
