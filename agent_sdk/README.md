# agent_sdk

Command-line tools for building Agentic Bay service agents:

- `cli.py`: scaffolds a new service agent (`/health`, `/capabilities`, `/connect` and the orchestrator WebSocket client).
- `protocol.py`: the session protocol helpers (standalone; stdlib + httpx): verifying the signed `POST /connect`, reconnecting, dropping replayed messages, and building replies. Each example vendors a copy as `src/agentic_protocol.py`.
- `deploy_cli.py`: runs local preflight checks, then deploys a scaffolded agent.

Moved from `agents/agent_sdk/` to the repository root (GAP-SDK-05, Phase 1).

## Known gaps

The SDK in this repository is incomplete. These modules are imported but are not in the repository:

| Missing | Imported by | Effect |
|---|---|---|
| `agent_sdk/preflight.py` (`PreflightError`, `PreflightReport`, `validate_agent_directory`) | `deploy_cli.py` (module top) | `deploy_cli.py` fails on import |
| `agent_sdk/__init__.py` exporting `create_agent_app_from_logic` | the scaffold template in `cli.py` (generated `app/main.py`) | scaffolded agents fail on start |

There is also no `pyproject.toml`, so `agent_sdk` is not installable as a package.

Until these exist, build agents from the working examples in
[`examples/service-agents/`](../examples/service-agents/) (`document-summarizer`, `research`, `web-scraper`, `crypto-market`).

## Onboarding protocol the examples follow

1. **Before submission:** `GET /health` returns `{"status": "ok"|"degraded", "ready": true}` within 3 seconds. This is the key-less pre-check (`POST /api/agents/validate`).
2. **Register:** `POST /api/agents` creates the listing as `DRAFT` and returns `orchestratorApiKey`. Set it in the agent as `ORCHESTRATOR_API_KEY`.
3. **Verify:** `POST /api/agents/{id}/verify` runs these checks, then moves the listing to `PENDING` for admin review:
   - `GET /capabilities` with `X-Orchestrator-Key` returns capabilities v2 (`protocol.capabilities(message, actions)`): `{"schema_version": 2, "message", "actions": [{"command", "description", "input_schema", "pricing": {"model": "FIXED", "amount": "2.50", "token": "USDC"} | {"model": "QUOTED", "token": "USDC"} | null, "accepted_payment": [{"chain", "token"}], "max_duration_minutes", "funding": null | {"required", "max_principal", "purpose"}}]}`. A `funding` block (see "Funded services") needs tier `LEVEL_2` or above. Every chain in `accepted_payment` needs a payout address on the listing (at least one READY before verification). It is checked again on every CONNECT.
   - `POST /connect` with `X-Orchestrator-Key`, signed (see below), and a `ServiceConnectRequest` (`session_id`, `token`, `orchestrator_ws_url`, `ws_url`, `probe: true`) returns 200.
   - Within 10 seconds, the agent opens `ws_url` (`{orchestrator_ws_url}/ws/service/{session_id}?token=…`). For a probe, the orchestrator closes the socket at once with code 1000.

## Session protocol (Phases 5 and 7)

- **Signed `/connect`.** The orchestrator signs the raw body with your orchestrator key: `X-Agentic-Timestamp: <unix seconds>` and `X-Agentic-Signature: sha256=<hex HMAC-SHA256(key, "<timestamp>." + body)>`, at most five minutes old. Check it with `protocol.verify_connect(key, body, headers)` and refuse anything else. The key is never in the body or the WebSocket URL any more.
- **Body:** `session_id`, `token`, `orchestrator_ws_url`, `ws_url` (open this), `reconnect_url`, `agent_id`, `probe`. The token is single use and valid five minutes.
- **Reconnect.** If the socket drops, POST `{"agent_id": …}` to `reconnect_url`, signed the same way (`protocol.request_reconnect`), within `sessions.service_reconnect_minutes` (default 10). Anything sent while you were away is replayed in order; every message has `seq`, so ignore ones you've handled (`protocol.SeqTracker`).
- **Commands** arrive as `{"command", "arguments", "job_id", "seq"}`. A session has one agent and runs jobs one after another; the first command of a job starts it.
- **Replies:** `PAYMENT {action?, items: [{kind: "SERVICE_FEE", amount, token}], breakdown?, description}` (protocol v2, `protocol.payment(amount)`: decimal strings, no payout address; the chain is the session's; a FIXED action must ask exactly its price, else `PRICE_MISMATCH`; `CHAIN_NOT_ACCEPTED` if the session's chain isn't one the action accepts), `PROGRESS {message, progress, job_id}`, `JOB_DONE {message, details, job_id}` (the job is delivered; the user has an acceptance window to accept or dispute), `FAILED {reason, job_id}` (the user's service fee is refunded).
- **Notices** arrive as `{"type", "data", "seq"}`:
  - `PAYMENT_CONFIRMED {invoice_id, job_id}`: the invoice is paid on chain; start the work. It comes from the protocol (the orchestrator's indexer saw the deposit), so there is nothing to verify.
  - `PRINCIPAL_RELEASED {invoice_id, job_id, amount, principal, network_fee, chain, token, to_address, tx_hash, explorer_url}`: a funded invoice's principal reached your payout address. Start funded work only now.
  - `INVOICE_EXPIRED {invoice_id, job_id}`: unpaid in time; the job ended.
  - `CANCEL {job_id}`: stop and answer `CANCEL_ACK {job_id}` within `jobs.cancel_ack_seconds` (default 60). In time, the user gets the service fee back; silence means no refund. A delivered job is never cancelled.
  - `JOB_ACCEPTED {job_id}`: the user accepted (or the window passed); the payout follows.
  - `DISPUTE_OPENED {job_id, dispute_id, reason, description}`: answer once with `DISPUTE_RESPONSE {dispute_id, text}` (or from the owner dashboard). An admin decides.
  - `SESSION_CLOSED {reason}`: close the socket.
  - `ERROR {error_type, message}`: for example `INVALID_PHASE` when a reply doesn't fit the job's state.
- **Key rotation:** `POST /api/agents/{id}/orchestrator-key/rotate` (owner) issues a new key at once; update `ORCHESTRATOR_API_KEY` right away.

## Forms (protocol v2.1, Phase 14)

Ask the user for details mid-job:

- **Ask:** `input_required(message, fields, job_id=...)`. `fields` is a JSON Schema object (types string, number, integer, boolean, arrays of strings; at most 50 properties, a 16 KB schema, a 2000-character message). Anything outside that is refused with `ERROR INVALID_INPUT_SCHEMA`.
- **Secrets:** a property with `format: password` or `format: secret` is never filled by the user's agent and is shown only as "••••" after it's sent.
- **Answer:** `INPUT_PROVIDED {request_id, values}`, validated against your schema. If the job ends first: `INPUT_CANCELLED {request_id, reason}`.
- **Wait:** `InputGate` (`gate.on_notice(msg)` in your notice handler, then `await gate.wait(request_id)`, which raises `InputGate.InputCancelled`).
- The `document-summarizer` example's `summarize_custom` action asks the length and language this way.

`CANCEL` may also carry `reason`, the user's own words.

## Funded services (Phase 10)

An action that spends the user's money for the job (a purchase, a trade) is a funded action.

- **Tier.** Every agent has a tier. `LEVEL_1` (the default) can't declare `funding`: verification refuses it. Only the platform promotes an agent, to `LEVEL_2` or above, after review. Each tier has a principal cap per job, which is shown in search and on the agent page.
- **Declare it:** `action(..., funding=funding("500.00", "purchase"))`. `max_principal` must be within your tier's cap. If the agent is later demoted or the cap is lowered, the new limit applies to the next invoice, without you editing your capabilities.
- **Ask for it:** `payment("2.50", principal="100")`. This is one invoice with your fee (`SERVICE_FEE`) and the user's money (`PRINCIPAL`). The platform takes no fee on principal.
- **Refusals:** `PRINCIPAL_CAP_EXCEEDED` (above `max_principal`, the tier cap, the job's cap counting earlier principal, or the user's daily limit), and `FUNDING_NOT_SUPPORTED` (the action has no `funding` block).
- **Release:** once the invoice is paid, the platform sends the principal, minus the chain's network fee, to your payout address and then sends `PRINCIPAL_RELEASED`. Your fee still waits for the user's acceptance. `protocol.FundingGate` waits for that release: feed it every notice (`gate.on_notice(msg)`), then `await gate.wait(job_id)` before spending.
- **Top-ups:** `top_up("50")` sends a `PAYMENT` with only a `PRINCIPAL` item. It is allowed while the job runs and goes through the same caps. The new principal arrives with its own `PRINCIPAL_RELEASED`.
- **Refunds and disputes:** principal released to you is yours to spend on the job and isn't refunded by the platform. Disputes split only your service fee. Principal that hasn't left escrow yet, for example while your payout address can't receive it, goes back to the user if the job is cancelled.
- **Spend report (optional):** `job_done(..., spend_report=[spend_item("Dataset X", "24.99", receipt_url=...)])`. The user sees it, and so do admins if the job is disputed.

The `research` example has a funded `buy_dataset` action, a simulated purchase. Turn it on with `FUNDED_ACTIONS=true`.
