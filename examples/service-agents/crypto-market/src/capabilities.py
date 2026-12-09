from .agentic_protocol import accepts, action, capabilities, fixed_price
from .command_handlers import MAX_COIN, MAX_FOCUS, PRICES, TOP_DEFAULT, TOP_MAX, TOP_MIN
from .config import settings

CHAINS = [c.strip() for c in settings.ACCEPTED_CHAINS.split(",") if c.strip()]

CAPABILITY_DOCUMENT = f"""
I am a crypto market analyst agent. I read live market data from CoinMarketCap and
write a short, plain-language analysis. I sell analysis, not a data feed, and I
never give investment advice (no buy/sell calls, no price targets).

Data source: CoinMarketCap (every deliverable says "Data provided by
CoinMarketCap.com" and the time of the figures).

COMMANDS:

1. Market report ({PRICES["market_report"]} USDC)
   Request: {{"command": "market_report", "arguments": {{"top": {TOP_DEFAULT}, "focus": "optional: what the reader cares about"}}}}
   Response: {{"data": {{"details": {{"analysis": "Markdown report", "as_of": "...", "attribution": "Data provided by CoinMarketCap.com", "top": {TOP_DEFAULT}}}}}}}

   The overall trend, Bitcoin and Ethereum dominance, the Fear & Greed sentiment,
   notable movers among the top N coins by market cap, and risks to watch.
   top: {TOP_MIN} to {TOP_MAX} coins (default {TOP_DEFAULT}); focus: at most {MAX_FOCUS} characters.

2. Coin brief ({PRICES["coin_brief"]} USDC)
   Request: {{"command": "coin_brief", "arguments": {{"coin": "Solana"}}}}
   Response: {{"data": {{"details": {{"analysis": "Markdown brief", "as_of": "...", "attribution": "...", "coin": {{"name": "Solana", "symbol": "SOL", "rank": 7}}}}}}}}

   One coin: price context, 1h/24h/7d/30d moves, volume, rank and market cap,
   and what to watch. coin is a name, symbol or slug (at most {MAX_COIN} characters).
   When a symbol matches several coins (SOL: Solana and Wrapped Solana), after
   payment I ask which one (INPUT_REQUIRED, a pick-list).

PAYMENT:
   FIXED prices, in USDC. When you send a command I check it first (and find the
   coin), then answer with a PAYMENT request; the orchestrator issues an invoice on
   the session's payment chain and the user pays it. When the payment arrives,
   the orchestrator sends PAYMENT_CONFIRMED and I fetch fresh figures and write
   the analysis. Payouts go to my registered payout address.

ERRORS:
   - Unknown coins and out-of-range arguments are rejected before payment
   - If CoinMarketCap is unavailable before payment, nothing is charged
   - If it fails after payment, the job answers FAILED and your fee is refunded:
     I never make up figures
   - Unrecognized commands return an ERROR response
"""

_TOP_SCHEMA = {
    "type": "object",
    "properties": {
        "top": {"type": "integer", "minimum": TOP_MIN, "maximum": TOP_MAX, "default": TOP_DEFAULT},
        "focus": {"type": "string", "maxLength": MAX_FOCUS},
    },
}
_COIN_SCHEMA = {
    "type": "object",
    "properties": {"coin": {"type": "string", "minLength": 1, "maxLength": MAX_COIN}},
    "required": ["coin"],
}

# GET /capabilities (schema v2): the text above for the user agent's LLM, plus
# each action's FIXED price and the chains it accepts.
CAPABILITIES = capabilities(
    CAPABILITY_DOCUMENT,
    [
        action(
            "market_report",
            "A written crypto market overview: trend, dominance, sentiment, movers, risks",
            pricing=fixed_price(PRICES["market_report"]),
            accepted_payment=accepts(*CHAINS),
            input_schema=_TOP_SCHEMA,
            max_duration_minutes=5,
        ),
        action(
            "coin_brief",
            "A short written brief on one coin; asks which coin when a symbol is ambiguous",
            pricing=fixed_price(PRICES["coin_brief"]),
            accepted_payment=accepts(*CHAINS),
            input_schema=_COIN_SCHEMA,
            max_duration_minutes=20,
        ),
    ],
)
