"""Phase 17 acceptance: an external client with only an API key (real Postgres and Redis).

It searches, starts a session, connects, picks a chain, runs an action, pays from
the key owner's platform wallet, accepts and reviews. Along the way: a key without
`payments:write`, or over its per-job limit, can't pay, and a key from another
mode is rejected.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select, text

from app.agents.orchestrator.agent import OrchestratorAgent
from app.api.dependencies.caller import get_caller_user
from app.api.routes import external
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.modes import NetworkMode
from app.core.platform_settings import SIM_CONFIRM_DELAY_SECONDS, platform_settings
from app.indexers.base import DepositWriter
from app.indexers.simulated import SimulatedIndexer
from app.main import app
from app.models.api_keys import ApiKey, ApiKeyScope
from app.models.invoices import Invoice, InvoiceStatus
from app.models.jobs import Job, JobStatus
from app.models.reviews import Review
from app.models.transfers import Transfer
from app.outbox.dispatcher import dispatch_pending
from app.payments.balances import sync_all
from app.payments.core.enums import Chain
from app.payments.transfer_engine import run_settlement
from app.services.api_key_service import ApiKeyService, KeyLimits
from tests_integration.test_chain_core import wipe_payments
from tests_integration.test_session_flow import Health, agent_http, people

__all__ = ["people"]

S = ApiKeyScope


@pytest.fixture
async def setup(people: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """The agent behind a mocked HTTP client, a funded ARC platform wallet, and keys."""
    await wipe_payments()
    orch = OrchestratorAgent(health_client=Health(), http_client=agent_http())  # type: ignore[arg-type]
    monkeypatch.setattr(external, "orchestrator", orch)
    buyer = people["buyer"]
    async with AsyncSessionLocal() as db:
        await platform_settings.set(db, SIM_CONFIRM_DELAY_SECONDS, 0, reason="integration")
        service = ApiKeyService(db)
        keys = {
            "full": (await service.generate_key(buyer.id, name="Full")).raw_key,
            "read": (
                await service.generate_key(
                    buyer.id, name="Read", scopes=[S.AGENTS_READ, S.SESSIONS_WRITE]
                )
            ).raw_key,
            "tight": (
                await service.generate_key(
                    buyer.id,
                    name="Tight",
                    limits=KeyLimits(spend_limit_per_job=Decimal("0.1")),
                )
            ).raw_key,
        }
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.TESTNET)
    async with AsyncSessionLocal() as db:
        keys["testnet"] = (await ApiKeyService(db).generate_key(buyer.id, name="T")).raw_key
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.LOCAL)

    # The wallet, through the user's own (token) routes
    app.dependency_overrides[get_caller_user] = lambda: buyer
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            wallet = (await http.post("/api/wallets/platform", json={"chain": "ARC"})).json()
            funded = await http.post(
                "/api/dev/simulate/fund",
                json={"chain": "ARC", "address": wallet["address"], "token": "USDC", "amount": "5"},
            )
            assert funded.status_code == 200, funded.text
    finally:
        app.dependency_overrides.clear()
    await SimulatedIndexer(Chain.ARC, AsyncSessionLocal).sweep(DepositWriter(AsyncSessionLocal))
    await dispatch_pending()
    await sync_all()

    yield {"orch": orch, "keys": keys, **people}

    async with AsyncSessionLocal() as db:
        await db.execute(
            delete(Review).where(Review.job_id.in_(select(Job.id).where(Job.buyer_id == buyer.id)))
        )
        await db.commit()
    await wipe_payments()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(ApiKey).where(ApiKey.user_id == buyer.id))
        await db.execute(text("DELETE FROM api_key_audit_logs WHERE user_id = :u"), {"u": buyer.id})
        await db.commit()


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def test_an_external_client_hires_pays_accepts_and_reviews(setup: dict[str, Any]) -> None:
    keys, orch, agent = setup["keys"], setup["orch"], setup["agent"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        api = "/external/v1"
        full = bearer(keys["full"])

        assert (await http.get(f"{api}/agents")).status_code == 401
        assert (await http.get(f"{api}/agents", headers=bearer(keys["testnet"]))).status_code == 401
        assert (
            await http.get("/api/sessions", headers={"x-api-key": keys["full"]})
        ).status_code == 401, "API keys work on /external/v1 only"

        found = await http.get(f"{api}/agents", params={"q": "Summarizer"}, headers=full)
        assert found.status_code == 200, found.text
        assert str(agent.id) in [a["id"] for a in found.json()["items"]]

        started = await http.post(f"{api}/sessions", json={"agentId": str(agent.id)}, headers=full)
        assert started.status_code == 201, started.text
        session = started.json()
        sid = session["id"]
        assert session["phase"] == "CONNECTED" and session["agentId"] == str(agent.id)
        assert session["eventsUrl"].endswith(f"/external/v1/ws/sessions/{sid}")

        options = (await http.get(f"{api}/sessions/{sid}/payment-options", headers=full)).json()
        assert options["chains"] == ["ARC"]
        chosen = await http.put(
            f"{api}/sessions/{sid}/payment-chain", json={"chain": "ARC"}, headers=full
        )
        assert chosen.status_code == 200 and chosen.json()["selected"] == "ARC"

        bad = await http.post(f"{api}/sessions/{sid}/actions", json={"action": "x"}, headers=full)
        assert bad.status_code == 422 and bad.json()["detail"]["code"] == "UNKNOWN_ACTION"
        ran = await http.post(
            f"{api}/sessions/{sid}/actions",
            json={"action": "summarize", "arguments": {"document": "q3.pdf"}},
            headers=full,
        )
        assert ran.status_code == 202, ran.text
        job_id = ran.json()["jobId"]

        # The agent bills
        items = [{"kind": "SERVICE_FEE", "amount": "0.5", "token": "USDC"}]
        await orch.handle_service_message(
            uuid.UUID(sid), json.dumps({"type": "PAYMENT", "data": {"items": items}})
        )
        events = (await http.get(f"{api}/sessions/{sid}/events", headers=full)).json()
        invoice_id = next(e for e in events["items"] if e["kind"] == "invoice")["data"]["id"]
        invoice = (await http.get(f"{api}/invoices/{invoice_id}", headers=full)).json()
        assert invoice["status"] == "PENDING"

        no_scope = await http.post(f"{api}/invoices/{invoice_id}/pay", headers=bearer(keys["read"]))
        assert no_scope.status_code == 403
        over = await http.post(f"{api}/invoices/{invoice_id}/pay", headers=bearer(keys["tight"]))
        assert over.status_code == 409 and over.json()["detail"]["code"] == "KEY_PER_JOB_LIMIT"
        paid = await http.post(f"{api}/invoices/{invoice_id}/pay", headers=full)
        assert paid.status_code == 202, paid.text
        assert paid.json()["status"] == "SUBMITTED"

        await run_settlement()
        await SimulatedIndexer(Chain.ARC, AsyncSessionLocal).sweep(DepositWriter(AsyncSessionLocal))
        await dispatch_pending()
        await dispatch_pending()
        assert (await http.get(f"{api}/jobs/{job_id}", headers=full)).json()[
            "status"
        ] == "IN_PROGRESS"

        # The agent delivers
        await orch.handle_service_message(
            uuid.UUID(sid),
            json.dumps({"type": "JOB_DONE", "data": {"message": "Done", "details": {"s": "ok"}}}),
        )
        accepted = await http.post(f"{api}/jobs/{job_id}/accept", headers=full)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "ACCEPTED"
        reviewed = await http.post(
            f"{api}/jobs/{job_id}/review", json={"rating": 5, "comment": "Great"}, headers=full
        )
        assert reviewed.status_code == 200, reviewed.text

    async with AsyncSessionLocal() as db:
        row = await db.get(Invoice, uuid.UUID(invoice_id))
        job = await db.get(Job, uuid.UUID(job_id))
        transfer = await db.get(Transfer, uuid.UUID(paid.json()["transferId"]))
    assert row is not None and row.status in (InvoiceStatus.PAID, InvoiceStatus.RELEASING)
    assert job is not None and job.status in (JobStatus.ACCEPTED, JobStatus.SETTLED)
    assert transfer is not None and transfer.api_key_id is not None
