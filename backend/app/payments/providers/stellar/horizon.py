"""A small async Horizon client over httpx (accounts, transactions, payments, submit).

Only what the provider and the indexer use. Envelopes are built and signed with the
Stellar SDK elsewhere; this module only moves JSON and XDR over HTTP.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

Factory = Callable[[], httpx.AsyncClient]

# Submission results that mean the transaction is in a closed ledger, but failed
# (its fee and sequence number are used up)
ON_LEDGER_FAILURES = frozenset({"tx_failed", "tx_fee_bump_inner_failed"})


class HorizonError(RuntimeError):
    """Horizon refused a request; `codes` are its result codes, when it gave them."""

    def __init__(self, status: int, message: str, codes: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.codes = codes or {}

    @property
    def transaction_code(self) -> str:
        """The transaction result code (`tx_bad_seq`, `tx_failed`, …), or ''."""
        code = self.codes.get("transaction")
        return str(code) if code else ""

    @property
    def operation_codes(self) -> list[str]:
        """The operations' result codes (`op_no_trust`, …)."""
        return [str(c) for c in self.codes.get("operations") or []]

    @property
    def on_ledger(self) -> bool:
        """The transaction was applied, unsuccessfully (it can't be resubmitted)."""
        return self.transaction_code in ON_LEDGER_FAILURES

    def describe(self) -> str:
        """A short reason for logs and `transfers.last_error`."""
        parts = [self.transaction_code, *self.operation_codes]
        return ", ".join(p for p in parts if p) or str(self)


class HorizonClient:
    """Horizon's REST API, and the friendbot where the network has one."""

    def __init__(
        self,
        base_url: str,
        *,
        friendbot_url: str = "",
        timeout: int = 30,
        client_factory: Factory | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.friendbot_url = friendbot_url
        self.timeout = timeout
        self._factory = client_factory or (lambda: httpx.AsyncClient(timeout=self.timeout))

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        async with self._factory() as client:
            response = await client.get(f"{self.base_url}{path}", params=params)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise HorizonError(response.status_code, f"GET {path}: {response.text[:300]}")
        body: dict[str, Any] = response.json()
        return body

    async def account(self, address: str) -> dict[str, Any] | None:
        """The account (sequence, balances, trustlines), or None if it doesn't exist."""
        return await self._get(f"/accounts/{address}")

    async def transaction(self, tx_hash: str) -> dict[str, Any] | None:
        """A transaction in a closed ledger, or None if Horizon doesn't know it."""
        return await self._get(f"/transactions/{tx_hash}")

    async def payments(
        self, address: str, *, cursor: str | None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """The account's payment operations after `cursor`, oldest first, each with
        its transaction (memo, ledger) joined in."""
        params: dict[str, Any] = {"order": "asc", "limit": limit, "join": "transactions"}
        if cursor:
            params["cursor"] = cursor
        body = await self._get(f"/accounts/{address}/payments", params)
        if body is None:
            return []
        records: list[dict[str, Any]] = body.get("_embedded", {}).get("records", [])
        return records

    async def submit(self, envelope_xdr: str) -> dict[str, Any]:
        """Submit synchronously; HorizonError carries the result codes on a refusal."""
        async with self._factory() as client:
            response = await client.post(f"{self.base_url}/transactions", data={"tx": envelope_xdr})
        body: dict[str, Any] = response.json() if response.content else {}
        if response.status_code >= 400:
            codes = (body.get("extras") or {}).get("result_codes") or {}
            title = body.get("title") or body.get("detail") or response.text[:300]
            raise HorizonError(response.status_code, f"submit: {title}", codes)
        return body

    async def fund(self, address: str) -> None:
        """Friendbot: create and fund the account (LOCAL and TESTNET)."""
        if not self.friendbot_url:
            raise HorizonError(0, "this network has no friendbot")
        async with self._factory() as client:
            response = await client.get(self.friendbot_url, params={"addr": address})
        # An account that already exists is fine (friendbot answers 400 then)
        if response.status_code >= 400 and "createAccountAlreadyExist" not in response.text:
            raise HorizonError(response.status_code, f"friendbot: {response.text[:300]}")


__all__ = ["ON_LEDGER_FAILURES", "HorizonClient", "HorizonError"]
