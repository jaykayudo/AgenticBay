from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.analyst as analyst
from src.analyst import AnalysisError, write_analysis
from src.cmc import cmc
from src.main import app

VALID_KEY = "test-orchestrator-key"


@pytest.fixture()
def client():
    return TestClient(app)


def test_capabilities_declare_both_actions_and_the_data_source(client):
    response = client.get("/capabilities", headers={"x-orchestrator-key": VALID_KEY})

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == 2
    assert "CoinMarketCap" in body["message"] and "PAYMENT" in body["message"]
    prices = {a["command"]: a["pricing"] for a in body["actions"]}
    assert prices == {
        "market_report": {"model": "FIXED", "amount": "0.5", "token": "USDC"},
        "coin_brief": {"model": "FIXED", "amount": "0.3", "token": "USDC"},
    }
    for item in body["actions"]:
        assert item["accepted_payment"] == [{"chain": "ARC", "token": "USDC"}]
        assert item["funding"] is None


def test_capabilities_need_the_orchestrator_key(client):
    assert client.get("/capabilities").status_code == 422
    assert client.get("/capabilities", headers={"x-orchestrator-key": "wrong"}).status_code == 401


def test_health_is_ok_with_both_keys(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["ready"] is True
    assert body["dependencies"]["coinmarketcap"] == "ok"


def test_health_is_degraded_without_a_coinmarketcap_key(client, monkeypatch):
    monkeypatch.setattr(cmc, "api_key", "")
    monkeypatch.setattr(cmc, "keyless", False)

    body = client.get("/health").json()

    assert body["status"] == "degraded" and body["ready"] is False
    assert "CMC_API_KEY" in body["reason"]


class FakeMessages:
    def __init__(self, content, stop_reason="end_turn"):
        self.reply = SimpleNamespace(content=content, stop_reason=stop_reason)
        self.kwargs = {}

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return self.reply


def fake_client(monkeypatch, content, stop_reason="end_turn"):
    messages = FakeMessages(content, stop_reason)
    monkeypatch.setattr(analyst, "_client", SimpleNamespace(messages=messages))
    return messages


@pytest.mark.asyncio
async def test_the_analysis_reads_only_text_blocks(monkeypatch):
    messages = fake_client(
        monkeypatch,
        [SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text="## Trend\nUp.")],
    )

    text = await write_analysis("Write a brief.", {"price_usd": 1}, focus="fees")

    assert text == "## Trend\nUp."
    assert messages.kwargs["model"] == "claude-haiku-5-5"
    assert messages.kwargs["output_config"] == {"effort": "low"}
    assert "fees" in messages.kwargs["messages"][0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
async def test_a_refusal_or_a_cut_off_analysis_is_an_error(monkeypatch, stop_reason):
    fake_client(monkeypatch, [SimpleNamespace(type="text", text="partial")], stop_reason)
    with pytest.raises(AnalysisError):
        await write_analysis("Write a brief.", {})
