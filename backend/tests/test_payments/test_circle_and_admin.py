"""The Circle provider against a fake client, webhook signatures, Solana RPC readiness,
the Arc USDC symbol clash, and the admin chain views by role."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.main import app
from app.models.admin import AdminRole
from app.models.agents import Agent, AgentStatus
from app.models.users import User, UserRole, UserStatus
from app.payments.chains.solana.readiness import solana_token_account_readiness
from app.payments.core.enums import Chain, NetworkMode, ReadinessStatus, TokenSymbol, TransferState
from app.payments.core.money import Money
from app.payments.custody.service import bootstrap_escrow, bootstrap_platform
from app.payments.payout import add_address
from app.payments.providers.circle.client import CircleBalance, CircleTransaction, CircleWallet
from app.payments.providers.circle.provider import build_gateway
from app.payments.providers.circle.webhook import CircleWebhookSignatureError, verify_signature
from app.payments.registry import chain_config, get_gateway
from tests.admin_helpers import admin_client, signed_in_admin

ARC_PAYOUT = "0x52908400098527886E0F7030069857D2E4169EE7"


@dataclass
class FakeCircle:
    """Records calls; answers like Circle's developer-controlled wallets API."""

    balances_by_wallet: dict[str, list[CircleBalance]] = field(default_factory=dict)
    states: dict[str, str] = field(default_factory=dict)
    transfers: list[dict[str, Any]] = field(default_factory=list)

    async def create_wallet(
        self, *, name: str, blockchain: str, wallet_set_id: str
    ) -> CircleWallet:
        return CircleWallet(
            id=f"w-{len(self.balances_by_wallet)}", address=ARC_PAYOUT, blockchain=blockchain
        )

    async def balances(self, wallet_id: str) -> list[CircleBalance]:
        return self.balances_by_wallet.get(wallet_id, [])

    async def transfer(self, **kwargs: Any) -> CircleTransaction:
        self.transfers.append(kwargs)
        return CircleTransaction(id="tx-1", state="INITIATED", tx_hash=None)

    async def transaction(self, transaction_id: str) -> CircleTransaction:
        return CircleTransaction(
            id=transaction_id, state=self.states[transaction_id], tx_hash="0xabc"
        )


# ── Arc's two USDCs ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", list(NetworkMode))
def test_arc_usdc_is_the_six_decimal_payment_token(mode: NetworkMode) -> None:
    config = chain_config(Chain.ARC, mode)
    assert config.native_token.symbol == TokenSymbol.USDC and config.native_token.decimals == 18
    assert config.usdc.decimals == 6 and not config.usdc.native
    assert config.tokens_by_symbol["USDC"] is config.usdc


# ── Circle provider ───────────────────────────────────────────────────────────


async def test_circle_wallets_balances_and_transfers(db: AsyncSession) -> None:
    fake = FakeCircle()
    config = chain_config(Chain.ARC, NetworkMode.TESTNET)
    gateway = build_gateway(config, fake)  # type: ignore[arg-type]

    ref = await gateway.wallets.create_wallet(db, label="escrow")
    fake.balances_by_wallet["w-0"] = [
        CircleBalance(symbol="USDC", token_address=None, amount="1.000000000000000001"),
        CircleBalance(symbol="USDC", token_address=config.usdc.address.upper(), amount="2.5"),
        CircleBalance(symbol="EURC", token_address="0xeurc", amount="9"),
    ]
    balances = await gateway.wallets.get_balances(db, ref.address)

    assert [(m.token.decimals, m.amount_base) for m in balances] == [
        (18, 10**18 + 1),
        (6, 2_500_000),
    ], "matched by token address, never by symbol alone"

    sent = await gateway.transfers.send(
        db, ref, ARC_PAYOUT, "", Money(1_250_000, config.usdc), "idem"
    )
    assert fake.transfers[0]["amount"] == "1.25", "Circle takes decimal strings"
    assert fake.transfers[0]["token_address"] == config.usdc.address
    for circle_state, ours in (
        ("INITIATED", TransferState.PENDING),
        ("COMPLETE", TransferState.CONFIRMED),
        ("DENIED", TransferState.FAILED),
    ):
        fake.states["tx-1"] = circle_state
        assert (await gateway.transfers.get(db, sent)).state == ours

    readiness = await gateway.addresses.check_can_receive(db, ARC_PAYOUT.lower(), config.usdc)
    assert readiness.status == ReadinessStatus.READY


@pytest.mark.parametrize("encode", ["hex", "base64", "header"])
def test_webhook_signature_accepts_our_hmac(monkeypatch: pytest.MonkeyPatch, encode: str) -> None:
    monkeypatch.setattr(settings, "CIRCLE_WEBHOOK_SECRET", "s3cret")
    body = json.dumps({"notificationType": "transactions.outbound"}).encode()
    digest = hmac.new(b"s3cret", body, hashlib.sha256).digest()
    signature = {
        "hex": digest.hex(),
        "base64": base64.b64encode(digest).decode(),
        "header": f"v1={digest.hex()},t=1",
    }[encode]

    verify_signature(body, signature)
    with pytest.raises(CircleWebhookSignatureError):
        verify_signature(body + b" ", signature)


def test_webhook_fails_closed_without_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CIRCLE_WEBHOOK_SECRET", "")
    with pytest.raises(CircleWebhookSignatureError):
        verify_signature(b"{}", "anything")


# ── Solana RPC readiness ──────────────────────────────────────────────────────


def rpc(answer: dict[str, Any], seen: list[dict[str, Any]]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, **answer})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_solana_rpc_readiness() -> None:
    usdc = chain_config(Chain.SOLANA, NetworkMode.TESTNET).usdc
    owner = "11111111111111111111111111111112"
    seen: list[dict[str, Any]] = []

    empty = await solana_token_account_readiness(
        "https://api.devnet.solana.com", owner, usdc, client=rpc({"result": {"value": []}}, seen)
    )
    found = await solana_token_account_readiness(
        "https://api.devnet.solana.com",
        owner,
        usdc,
        client=rpc({"result": {"value": [{"pubkey": "x"}]}}, seen),
    )
    failed = await solana_token_account_readiness(
        "https://api.devnet.solana.com",
        owner,
        usdc,
        client=rpc({"error": {"code": -32602, "message": "Invalid param"}}, seen),
    )
    unset = await solana_token_account_readiness("", owner, usdc)

    assert empty.status == ReadinessStatus.NOT_READY and "token account" in empty.detail
    assert found.status == ReadinessStatus.READY
    assert failed.status == ReadinessStatus.NOT_READY and "Invalid param" in failed.detail
    assert unset.status == ReadinessStatus.NOT_READY
    assert seen[0]["method"] == "getTokenAccountsByOwner"
    assert seen[0]["params"][:2] == [owner, {"mint": usdc.address}]


# ── Admin views ───────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


async def an_agent_with_history(db: AsyncSession) -> Agent:
    owner = User(email="owner@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE)
    db.add(owner)
    await db.flush()
    agent = Agent(
        owner_id=owner.id,
        name="Payee",
        slug="payee",
        description="d",
        base_url="https://payee.example",
        status=AgentStatus.ACTIVE,
    )
    db.add(agent)
    await db.flush()
    await add_address(db, agent.id, chain="ARC", address=ARC_PAYOUT, user_id=owner.id)
    await add_address(db, agent.id, chain="ARC", address="0x" + "ab" * 20, user_id=owner.id)
    return agent


@pytest.mark.parametrize("role", list(AdminRole))
async def test_every_admin_reads_payout_history(db: AsyncSession, role: AdminRole) -> None:
    agent = await an_agent_with_history(db)
    _, headers = await signed_in_admin(db, "a@ops.io", role)
    async with admin_client(db) as client:
        response = await client.get(
            f"/api/admin/agents/{agent.id}/payout-addresses", headers=headers
        )
        missing = await client.get(
            f"/api/admin/agents/{uuid.uuid4()}/payout-addresses", headers=headers
        )

    assert response.status_code == 200 and missing.status_code == 404
    rows = response.json()
    assert len(rows) == 2 and all(len(r["checks"]) == 1 for r in rows)
    assert all(r["createdByUserId"] == str(agent.owner_id) for r in rows)


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (AdminRole.SUPERADMIN, True),
        (AdminRole.FINANCE, True),
        (AdminRole.OPS, False),
    ],
)
async def test_wallets_view_is_for_money_roles(
    db: AsyncSession, role: AdminRole, allowed: bool
) -> None:
    await bootstrap_platform(db, Chain.ARC)
    await bootstrap_escrow(db, Chain.ARC, 2)
    await bootstrap_escrow(db, Chain.STELLAR, 1)
    await get_gateway(Chain.STELLAR).escrow.allocate(db, uuid.uuid4())
    _, headers = await signed_in_admin(db, "m@ops.io", role)
    async with admin_client(db) as client:
        response = await client.get("/api/admin/wallets", headers=headers)

    if not allowed:
        assert response.status_code == 403
        return
    body = response.json()
    assert {p["purpose"] for p in body["platform"]} == {"FEES", "GAS"}
    assert len(body["escrow"]) == 3
    shared = next(e for e in body["escrow"] if e["kind"] == "SHARED_ACCOUNT")
    assert shared["chain"] == "STELLAR" and shared["nextMuxedId"] == 2
