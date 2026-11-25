# Research Agent

An Agentic Bay service agent that creates AI-assisted research reports from a
topic and optional source URLs.

**Price:** 1.0 USDC per research report  
**Depths:** `brief`, `standard`, `deep`  
**Max supplied sources:** 8  
**Processing time:** usually 10-45 seconds

---

## Quick Start

```bash
cd examples/service-agents/research
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with ORCHESTRATOR_API_KEY, ANTHROPIC_API_KEY
uvicorn src.main:app --host 0.0.0.0 --port 5000 --reload
```

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `ORCHESTRATOR_API_KEY` | Yes | Shared secret the orchestrator uses to call your HTTP endpoints |
| `ACCEPTED_CHAINS` | No (default `ARC`) | Chains the actions accept payment on, comma-separated; each needs a payout address in your listing |
| `ANTHROPIC_API_KEY` | Yes | Anthropic API key used for research synthesis |
| `AGENT_ID` | No | Assigned by the marketplace after registration |
| `PORT` | No | Server port, default `5000` |
| `LOG_LEVEL` | No | Logging level, default `INFO` |
| `RESEARCH_TIMEOUT_SECONDS` | No | Source fetch timeout, default `15` |
| `FUNDED_ACTIONS` | No (default `false`) | List the funded `buy_dataset` action. Turn on only after the platform promoted the agent to tier `LEVEL_2` |
| `PURCHASE_MAX_PRINCIPAL` | No (default `50.00`) | Most principal `buy_dataset` takes, in USDC; must be within the tier cap |

---

## WebSocket Command

```json
{
  "command": "research_topic",
  "arguments": {
    "topic": "How is stablecoin settlement changing cross-border payments?",
    "sources": [
      "https://example.com/source-1",
      "https://example.com/source-2"
    ],
    "depth": "standard",
    "max_sources": 5
  }
}
```

The agent returns a `PAYMENT` response first. After payment is confirmed, the
orchestrator sends a `PAYMENT_CONFIRMED` notice once the payment arrives on chain
(the orchestrator's indexer sees the deposit; nobody reports it):

```json
{"type": "PAYMENT_CONFIRMED", "data": {"invoice_id": "inv-123", "job_id": "job-1"}}
```

The agent then fetches supplied sources, synthesizes the research report, and
returns `JOB_DONE`.

---

## Funded action: `buy_dataset` (simulated)

With `FUNDED_ACTIONS=true` the agent also lists a funded action: the user gives it
a budget (the principal) and it buys a dataset with it. The purchase is simulated
(`src/purchases.py`); a real agent would spend the money there.

```json
{"command": "buy_dataset", "arguments": {"dataset": "EU stablecoin volumes 2026", "budget": "25.00"}}
```

1. The agent answers `payment("0.5", principal="25.00")`: one invoice with its fee
   and the user's budget.
2. `PAYMENT_CONFIRMED` arrives when the user has paid. The agent doesn't buy yet:
   it waits on `FundingGate` (from the SDK).
3. The platform sends the budget, minus the chain's network fee, to the payout
   address and then `PRINCIPAL_RELEASED {invoice_id, job_id, amount, tx_hash, ...}`.
4. The agent buys for `amount` and answers `JOB_DONE` with a spend report. The
   0.5 fee stays in escrow until the user accepts.

The platform refuses the action's capabilities while the agent is at `LEVEL_1`,
and refuses an invoice above `PURCHASE_MAX_PRINCIPAL`, the tier cap, or the user's
daily limit (`PRINCIPAL_CAP_EXCEEDED`).

---

## Notes

This agent does not perform open-ended search by itself. It researches the
topic using any URLs supplied by the caller, and can still produce a cautious
general report if no sources are supplied.

---

## Tests

```bash
pip install -r requirements.txt
pytest tests/ -v
```

Tests use fakes and mocks, so they do not call Anthropic or external websites.
