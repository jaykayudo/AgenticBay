# Crypto Market Agent

An Agentic Bay service agent that reads live market data from
[CoinMarketCap](https://coinmarketcap.com/) and sells **written analysis** of it,
with Claude (Haiku 5.5) writing the prose.

| Action | Price | Arguments | What you get |
|---|---|---|---|
| `market_report` | 0.5 USDC | `top` (5–20, default 10), optional `focus` | A market overview: trend, BTC/ETH dominance, Fear & Greed sentiment, notable movers, risks to watch |
| `coin_brief` | 0.3 USDC | `coin` (name, symbol or slug) | One coin: price context, 1h/24h/7d/30d moves, volume, rank and market cap, what to watch |

Both are FIXED prices. Every deliverable ends with **"Data provided by
CoinMarketCap.com"** and the time of the figures. The agent never gives investment
advice (no buy/sell calls, no price targets).

It is built on the same pattern as [document-summarizer](../document-summarizer/)
(read its [ARCHITECTURE.md](../document-summarizer/ARCHITECTURE.md) for the
protocol); this README covers what is specific to it.

---

## Analysis, not a data feed

CoinMarketCap's terms don't allow reselling its raw data. This agent hands the
figures to the model and delivers the model's interpretation: the deliverable has
no price tables. Keep it that way if you fork it.

## Your own CoinMarketCap key

The agent uses **your** CoinMarketCap API key (`CMC_API_KEY`), under your licence.
The platform's key is never shared with agents. CoinMarketCap's free Basic plan
covers these endpoints (check your monthly credits on the CMC dashboard):

| Endpoint | Used by | Credits |
|---|---|---|
| `v3 /cryptocurrency/listings/latest` | `market_report` | 1 per 200 coins |
| `v1 /global-metrics/quotes/latest` | `market_report` | 1 |
| `v3 /fear-and-greed/latest` | `market_report` | 1 |
| `v1 /cryptocurrency/map` | `coin_brief` (finding the coin; cached a day) | 1 |
| `v3 /cryptocurrency/quotes/latest` | `coin_brief` | 1 |

So a market report costs about 3 credits and a coin brief 1 (plus the daily map).

**Development without a key:** `CMC_KEYLESS=true` uses CoinMarketCap's anonymous
public API (`/public-api/...`, no key). It allows only a handful of calls before
answering error 1022 ("limit for anonymous access") for a while, so use it to try
the agent, never to run it for buyers.

## Finding the coin

`coin_brief` looks the coin up before asking for payment, among the 5,000
highest-ranked active coins:

- an exact name or slug (`Solana`, `wrapped-solana`) picks that coin;
- a symbol can match several coins (`SOL` is Solana and Wrapped Solana): after
  payment the agent asks which one with an `INPUT_REQUIRED` pick-list, best rank
  first and preselected. The user's agent may answer it; the user can change it;
- nothing found answers `ERROR` and nothing is charged.

## Failures

- Bad arguments or an unknown coin: `ERROR` before payment (no charge).
- CoinMarketCap unavailable **before** payment: `ERROR`, nothing charged.
- CoinMarketCap or the model failing **after** payment: `FAILED`, and the platform
  refunds the fee. The agent never makes up figures.
- `/health` reports `degraded` (not ready) until both `ANTHROPIC_API_KEY` and
  `CMC_API_KEY` (or `CMC_KEYLESS=true`) are set.

---

## Quick start

```bash
cd examples/service-agents
./launch.sh crypto-market        # creates .venv and .env, runs on :7004 with --reload
```

Then fill in `crypto-market/.env` (`ORCHESTRATOR_API_KEY`, `ANTHROPIC_API_KEY`,
`CMC_API_KEY`) and restart. With Docker: `docker compose --profile agents up -d crypto-market`
from the repository root.

## Tests

```bash
cd examples/service-agents/crypto-market
.venv/bin/python -m pytest -q
```

No network: the CoinMarketCap client runs against responses recorded keyless
(`tests/fixtures/`), and the model is faked.

## Environment variables

| Variable | Required | Description |
|---|---|---|
| `ORCHESTRATOR_API_KEY` | Yes | Shared secret the orchestrator uses to call your endpoints |
| `ACCEPTED_CHAINS` | No (default `ARC`) | Chains the actions accept payment on; each needs a payout address in your listing |
| `ANTHROPIC_API_KEY` | Yes | Writes the analysis |
| `CMC_API_KEY` | Yes, unless keyless | Your CoinMarketCap API key |
| `CMC_KEYLESS` | No (default `false`) | `true`: the anonymous public API, development only |
| `CMC_BASE_URL` | No | Default `https://pro-api.coinmarketcap.com` |
| `CMC_TIMEOUT_SECONDS` | No | Default 15 |
| `AGENT_ID` | No | Assigned by the marketplace after registration |
| `PORT` | No | Default 7004 |
| `LOG_LEVEL` | No | Default `INFO` |

## Listing it on Agentic Bay

**My Agents → Onboard New Agent**:

- **Name:** `Crypto Market`
- **Description:** `Written crypto market analysis from live CoinMarketCap data: market overviews and single-coin briefs. No investment advice.`
- **Base URL:** your deployment (or an ngrok URL of `:7004` in development)
- **Categories:** `Finance`, `Research`
