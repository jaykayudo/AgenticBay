"""Whether a Solana address can receive an SPL token: its token account exists (RPC)."""

from __future__ import annotations

from typing import Any

import httpx

from app.payments.core.tokens import TokenRef
from app.payments.core.types import Readiness, not_ready, ready


async def solana_token_account_readiness(
    rpc_url: str, owner: str, token: TokenRef, *, client: httpx.AsyncClient | None = None
) -> Readiness:
    """READY if `owner` has a token account for the mint (getTokenAccountsByOwner)."""
    if not rpc_url:
        return not_ready("SOLANA_RPC_URL is not configured, so readiness can't be checked.")
    body: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTokenAccountsByOwner",
        "params": [owner, {"mint": token.address}, {"encoding": "jsonParsed"}],
    }
    http = client or httpx.AsyncClient(timeout=10)
    try:
        response = await http.post(rpc_url, json=body)
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return not_ready(f"Couldn't reach the Solana RPC ({exc.__class__.__name__}); try again.")
    finally:
        if client is None:
            await http.aclose()
    if "error" in data:
        return not_ready(f"Solana RPC error: {data['error'].get('message', 'unknown')}")
    accounts = (data.get("result") or {}).get("value") or []
    if not accounts:
        return not_ready(
            f"The address has no {token.symbol.value} token account. Receive any "
            f"{token.symbol.value} once (or create the associated token account) first."
        )
    return ready(f"{token.symbol.value} token account exists.")
