"""USD hints next to native balances in user wallets (Phase 20, D-127 item 4).

Display only (D-125): computed in the route layer, never in the wallet service, so the
money path stays free of prices. USDC needs no hint.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from app.market_data import ATTRIBUTION, quote
from app.payments.registry import get_gateway


async def wallet_usd_hints(chain: str, balances: dict[str, str]) -> dict[str, Any]:
    """{"usdHints": {"SOL": "0.63"}, "priceAsOf": …, "attribution": …} for one wallet."""
    from app.payments.core.enums import Chain  # noqa: PLC0415

    usdc = get_gateway(Chain(chain)).config.usdc.symbol.value
    hints: dict[str, str] = {}
    as_of = None
    for symbol, amount in balances.items():
        if symbol == usdc:
            continue
        q = await quote(symbol)
        if q is None:
            continue
        try:
            value = Decimal(amount) * q.usd
        except InvalidOperation:
            continue
        hints[symbol] = f"{value:.2f}"
        as_of = q.as_of if as_of is None else min(as_of, q.as_of)
    return {
        "usdHints": hints,
        "priceAsOf": as_of,
        "attribution": ATTRIBUTION if hints else None,
    }
