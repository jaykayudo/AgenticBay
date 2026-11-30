"""An in-memory Horizon for unit tests: accounts, friendbot, submit, lookups, payments.

It checks what the real network checks that matters to us: every signature against
the signer's key and the envelope hash, the sequence number, trustlines on payment,
and it charges the fee to the fee bump's source when there is one. Failure modes
can be forced: `fail_next` returns a submission error, `apply_then_timeout` applies
the transaction and then answers 504 (a crash after Horizon accepted it).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from stellar_sdk import FeeBumpTransactionEnvelope, Keypair, MuxedAccount, TransactionBuilder
from stellar_sdk.operation import ChangeTrust, CreateAccount, Payment

BASE = "http://horizon.test"
STROOP = Decimal("0.0000001")


@dataclass
class FakeAccount:
    sequence: int
    xlm: Decimal
    lines: dict[str, Decimal] = field(default_factory=dict)  # "CODE:ISSUER" → balance


class FakeHorizon:
    """Horizon and friendbot for one network passphrase."""

    def __init__(self, passphrase: str) -> None:
        self.passphrase = passphrase
        self.accounts: dict[str, FakeAccount] = {}
        self.transactions: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, list[dict[str, Any]]] = {}
        self.submissions: list[str] = []
        self.fail_next: str | None = None
        self.apply_then_timeout = False
        self._ledger = itertools.count(100)
        self._op = itertools.count(1)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    # ── State helpers ──────────────────────────────────────────────────────────

    def fund(self, address: str, xlm: str = "10000") -> None:
        self.accounts.setdefault(address, FakeAccount(sequence=1 << 32, xlm=Decimal(xlm)))

    def balance(self, address: str, asset: str) -> Decimal:
        account = self.accounts[address]
        return account.xlm if asset == "native" else account.lines.get(asset, Decimal(0))

    def add_payment(self, record: dict[str, Any]) -> dict[str, Any]:
        """A payment record into `record["to"]`, as Horizon lists it."""
        op_id = str((next(self._ledger) << 32) | (1 << 12) | 1)
        full = {
            "id": op_id,
            "paging_token": op_id,
            "type": "payment",
            "transaction_successful": True,
            "created_at": "2026-11-25T10:00:00Z",
            "transaction_hash": f"{len(self.transactions) + len(self.payments):064x}",
            **record,
        }
        self.payments.setdefault(full["to"], []).append(full)
        return full

    # ── HTTP ───────────────────────────────────────────────────────────────────

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        parts = [p for p in url.path.split("/") if p]
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if parts == ["friendbot"]:
            if query["addr"] in self.accounts:
                return httpx.Response(400, text="createAccountAlreadyExist")
            self.fund(query["addr"])
            return httpx.Response(200, json={"successful": True})
        if request.method == "POST" and parts == ["transactions"]:
            return self._submit(parse_qs(request.content.decode())["tx"][0])
        if parts[:1] == ["accounts"] and len(parts) == 2:
            account = self.accounts.get(parts[1])
            if account is None:
                return httpx.Response(404, json={"status": 404})
            return httpx.Response(200, json=self._account_json(parts[1], account))
        if parts[:1] == ["accounts"] and parts[2:] == ["payments"]:
            records = self.payments.get(parts[1], [])
            cursor = query.get("cursor")
            if cursor:
                records = [r for r in records if int(r["paging_token"]) > int(cursor)]
            limit = int(query.get("limit", 10))
            return httpx.Response(200, json={"_embedded": {"records": records[:limit]}})
        if parts[:1] == ["transactions"] and len(parts) == 2:
            found = self.transactions.get(parts[1])
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={})
        return httpx.Response(404, json={"status": 404})

    def _account_json(self, address: str, account: FakeAccount) -> dict[str, Any]:
        balances: list[dict[str, Any]] = [{"asset_type": "native", "balance": f"{account.xlm:.7f}"}]
        for key, amount in account.lines.items():
            code, issuer = key.split(":")
            balances.append(
                {
                    "asset_type": "credit_alphanum4",
                    "asset_code": code,
                    "asset_issuer": issuer,
                    "balance": f"{amount:.7f}",
                    "limit": "922337203685.4775807",
                    "is_authorized": True,
                }
            )
        return {"id": address, "sequence": str(account.sequence), "balances": balances}

    def _error(self, codes: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            400, json={"title": "Transaction Failed", "extras": {"result_codes": codes}}
        )

    def _verify(self, envelope: Any, signer: str) -> bool:
        key = Keypair.from_public_key(signer)
        return any(
            sig.signature_hint == key.signature_hint()
            and _verifies(key, envelope.hash(), sig.signature)
            for sig in envelope.signatures
        )

    def _submit(self, xdr: str) -> httpx.Response:
        self.submissions.append(xdr)
        if self.fail_next:
            code, self.fail_next = self.fail_next, None
            return self._error({"transaction": code})
        envelope = TransactionBuilder.from_xdr(xdr, self.passphrase)
        tx_hash = envelope.hash_hex()
        if tx_hash in self.transactions:
            return self._error({"transaction": "tx_bad_seq"})  # already applied
        fee_source = None
        inner = envelope
        if isinstance(envelope, FeeBumpTransactionEnvelope):
            fee_source = envelope.transaction.fee_source.account_id
            if not self._verify(envelope, fee_source):
                return self._error({"transaction": "tx_bad_auth"})
            inner = envelope.transaction.inner_transaction_envelope
        source = inner.transaction.source.account_id
        account = self.accounts.get(source)
        if account is None:
            return self._error({"transaction": "tx_no_source_account"})
        if not self._verify(inner, source):
            return self._error({"transaction": "tx_bad_auth"})
        if inner.transaction.sequence != account.sequence + 1:
            return self._error({"transaction": "tx_bad_seq"})
        fee = Decimal(inner.transaction.fee) * STROOP
        payer = self.accounts[fee_source] if fee_source else account
        payer.xlm -= fee
        account.sequence += 1
        op_codes = [self._apply(source, op) for op in inner.transaction.operations]
        ok = all(code == "op_success" for code in op_codes)
        self.transactions[tx_hash] = {
            "hash": tx_hash,
            "ledger": next(self._ledger),
            "successful": ok,
            "fee_charged": str(inner.transaction.fee),
            "memo": getattr(inner.transaction.memo, "memo_id", None)
            or (getattr(inner.transaction.memo, "memo_text", b"") or b"").decode()
            or None,
        }
        if not ok:
            failed = "tx_fee_bump_inner_failed" if fee_source else "tx_failed"
            return self._error({"transaction": failed, "operations": op_codes})
        if self.apply_then_timeout:
            self.apply_then_timeout = False
            return httpx.Response(504, json={"title": "Timeout"})
        return httpx.Response(200, json=self.transactions[tx_hash])

    def _apply(self, source: str, op: Any) -> str:
        if isinstance(op, ChangeTrust):
            key = f"{op.asset.code}:{op.asset.issuer}"
            self.accounts[source].lines.setdefault(key, Decimal(0))
            return "op_success"
        if isinstance(op, CreateAccount):
            self.fund(op.destination, str(op.starting_balance))
            return "op_success"
        if isinstance(op, Payment):
            destination = op.destination
            to = destination.account_id if isinstance(destination, MuxedAccount) else destination
            amount = Decimal(op.amount)
            target = self.accounts.get(to)
            if target is None:
                return "op_no_destination"
            if op.asset.is_native():
                self.accounts[source].xlm -= amount
                target.xlm += amount
                return "op_success"
            key = f"{op.asset.code}:{op.asset.issuer}"
            if key not in target.lines:
                return "op_no_trust"
            if source != op.asset.issuer:
                if self.accounts[source].lines.get(key, Decimal(0)) < amount:
                    return "op_underfunded"
                self.accounts[source].lines[key] -= amount
            target.lines[key] += amount
            return "op_success"
        return "op_not_supported"


def _verifies(key: Keypair, data: bytes, signature: bytes) -> bool:
    try:
        key.verify(data, signature)
    except Exception:  # noqa: BLE001 - BadSignatureError
        return False
    return True


__all__ = ["BASE", "FakeHorizon"]
