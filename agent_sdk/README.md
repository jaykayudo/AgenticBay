# agent_sdk

Command-line tools for building Agentic Bay service agents:

- `cli.py`: scaffolds a new service agent (`/health`, `/capabilities`, `/connect` and the orchestrator WebSocket client).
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
[`examples/service-agents/`](../examples/service-agents/) (`document-summarizer`, `research`, `web-scraper`).

## Onboarding protocol the examples follow

1. **Before submission:** `GET /health` returns `{"status": "ok"|"degraded", "ready": true}` within 3 seconds. This is the key-less pre-check (`POST /api/agents/validate`).
2. **Register:** `POST /api/agents` creates the listing as `DRAFT` and returns `orchestratorApiKey`. Set it in the agent as `ORCHESTRATOR_API_KEY`.
3. **Verify:** `POST /api/agents/{id}/verify` runs these checks, then moves the listing to `PENDING` for admin review:
   - `GET /capabilities` with `X-Orchestrator-Key` returns `{"message": "<string>"}`.
   - `POST /connect` with `X-Orchestrator-Key` and a `ServiceConnectRequest` (`session_id`, `token`, `orchestrator_ws_url`, `orchestrator_key`, `probe: true`) returns 200.
   - Within 10 seconds, the agent opens `{orchestrator_ws_url}/ws/service/{session_id}?token=…&key=…`. For a probe, the orchestrator closes the socket at once with code 1000.
