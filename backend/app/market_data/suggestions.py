"""A suggested network fee per chain (Phase 20; D-125 "the screen may suggest one").

The 30-day average gas of a payout leg, in USDC, plus a margin, rounded up. On Arc gas
is USDC, so no price is needed; elsewhere SOL or XLM gas is converted with fresh
quotes. Only a suggestion for the admin: the fee stays what an admin sets (D-46), and
nothing applies it automatically (prices never move money).
"""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.market_data import quote, usd_value
from app.payments.network_fees import average_gas_30d
from app.payments.registry import enabled_chains, get_gateway

MARGIN = Decimal("1.2")  # 20 % over the average, so ordinary gas swings stay covered


async def suggested_network_fees(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """{chain: {"token", "amountBase" | None, "gasToken", "gasAverageBase", "priceAsOf",
    "margin", "reason"}} for chains with gas history."""
    averages = await average_gas_30d(db)
    out: dict[str, dict[str, Any]] = {}
    for chain in enabled_chains():
        average = averages.get(chain.value)
        if not average:
            continue
        config = get_gateway(chain).config
        usdc = config.usdc
        gas_token = config.token(average["token"])
        gas_base = int(average["averageBase"])
        entry: dict[str, Any] = {
            "token": usdc.symbol.value,
            "gasToken": gas_token.symbol.value,
            "gasAverageBase": str(gas_base),
            "margin": "20%",
            "priceAsOf": None,
            "reason": None,
        }
        if gas_token == usdc:  # Arc: gas is USDC already
            usdc_base = Decimal(gas_base) * MARGIN
        else:
            gas_usd = await usd_value(gas_base, gas_token)
            usdc_quote = await quote(usdc.symbol.value)
            if gas_usd is None or usdc_quote is None:
                out[chain.value] = {**entry, "amountBase": None, "reason": "price unavailable"}
                continue
            native = await quote(gas_token.symbol.value)
            entry["priceAsOf"] = native.as_of.isoformat() if native else None
            usdc_base = gas_usd / usdc_quote.usd * MARGIN * (Decimal(10) ** usdc.decimals)
        amount = max(int(usdc_base.to_integral_value(rounding=ROUND_CEILING)), 1)
        out[chain.value] = {**entry, "amountBase": str(amount)}
    return out
