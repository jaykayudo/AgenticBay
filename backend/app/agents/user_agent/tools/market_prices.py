"""`get_usd_prices`: USD prices of the network-fee tokens, for explanations (Phase 20, D-132 b).

Always in the tool list (a fixed list keeps thinking blocks valid across turns). It
reads the price oracle's Redis cache only, never CoinMarketCap itself, and only fresh
quotes (P-4). Its scope is narrow on purpose: explaining network fees in dollars and
sanity-checking a funded job's amounts. General price or market questions go to the
`crypto-market` service agent. The result only reaches the model's reply: invoices are
paid exactly as issued, so a price can never change what moves (D-125).
"""

from __future__ import annotations

from typing import Any

from app.agents.user_agent.tools.base import Tool
from app.market_data import ASSETS, ATTRIBUTION, quote

OUT_OF_SCOPE = (
    "I only have USD prices for USDC, XLM and SOL, to explain network fees. For other "
    "coins or market questions, the marketplace has a crypto-market service agent that "
    "sells market analysis: offer to search for it."
)


class UsdPricesTool(Tool):
    """LLM tool: fresh USD prices of USDC, XLM and SOL from the platform's cache."""

    name = "get_usd_prices"
    description = (
        "Current USD prices of USDC, XLM and SOL (the tokens network fees are paid in), "
        "from CoinMarketCap via the platform's cache. Use it ONLY to explain a network fee "
        "or gas cost in dollars, or to sanity-check a funded job's amounts in USD with the "
        "user. Never use it to decide or change a payment: invoices are in USDC and are "
        "paid exactly as issued. It does NOT answer general crypto price or market "
        "questions (other coins, trends, advice): for those, tell the user about the "
        "crypto-market service agent and offer to search for it. When you mention a "
        "price, include the attribution line from the result. If a price is unavailable, "
        "say so; never guess one."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "assets": {
                "type": "array",
                "items": {"type": "string", "enum": list(ASSETS)},
                "description": "Which prices; default all three.",
            }
        },
    }

    async def execute(self, input: dict[str, Any]) -> dict[str, Any]:
        """The fresh quotes asked for; unknown assets get the crypto-market suggestion."""
        asked = [str(a).upper() for a in (input.get("assets") or ASSETS)]
        unknown = [a for a in asked if a not in ASSETS]
        if unknown:
            return {"error": f"Not available: {', '.join(unknown)}. {OUT_OF_SCOPE}"}

        prices: list[dict[str, str]] = []
        unavailable: list[str] = []
        for asset in dict.fromkeys(asked):
            q = await quote(asset)
            if q is None:
                unavailable.append(asset)
            else:
                prices.append({"asset": asset, "usd": str(q.usd), "as_of": q.as_of.isoformat()})
        result: dict[str, Any] = {
            "prices": prices,
            "unavailable": unavailable,
            "note": "Estimates for explanation only; never used for any payment.",
        }
        if prices:
            result["attribution"] = ATTRIBUTION
        else:
            result["message"] = "Prices are unavailable right now; don't estimate them."
        return result
