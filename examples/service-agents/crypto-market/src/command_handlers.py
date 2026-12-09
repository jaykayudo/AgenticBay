"""crypto-market's commands: `market_report` (0.5 USDC) and `coin_brief` (0.3 USDC).

Both are FIXED-price analyses. The command is checked first (and, for `coin_brief`,
the coin is looked up) so nothing is charged for a request we can't serve. Once the
payment is confirmed the agent fetches fresh figures and writes the analysis. If
CoinMarketCap or the model fails after payment, the job answers FAILED and the
platform refunds the fee: no numbers are ever made up.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from .agentic_protocol import InputGate, failed, input_required, job_done, payment
from .analyst import (
    ATTRIBUTION,
    COIN_BRIEF_TASK,
    MARKET_REPORT_TASK,
    AnalysisError,
    attribution_line,
    write_analysis,
)
from .cmc import CmcError, cmc, find_coins
from .session_manager import SessionManager, SessionState

logger = logging.getLogger(__name__)

PRICES = {"market_report": "0.5", "coin_brief": "0.3"}
TOP_MIN, TOP_MAX, TOP_DEFAULT = 5, 20, 10
MAX_FOCUS = 200
MAX_COIN = 60
INPUT_TIMEOUT_SECONDS = 15 * 60
ATTRIBUTION_URL = "https://coinmarketcap.com/"


async def handle_command(
    session_id: str,
    command: str,
    arguments: dict[str, Any],
    session_manager: SessionManager,
) -> dict[str, Any] | None:
    """Main command router."""
    handlers = {
        "market_report": _handle_market_report,
        "coin_brief": _handle_coin_brief,
        "payment_confirmed": _handle_payment_confirmed,
    }
    handler = handlers.get(command)
    if handler is None:
        return _error(f"Unknown command: {command}")
    return await handler(session_id, arguments, session_manager)


def _error(message: str) -> dict[str, Any]:
    return {"type": "ERROR", "data": {"message": message}}


async def _handle_market_report(
    session_id: str, arguments: dict[str, Any], session_manager: SessionManager
) -> dict[str, Any]:
    try:
        top = int(arguments.get("top", TOP_DEFAULT))
    except (TypeError, ValueError):
        return _error("top must be a whole number")
    if not TOP_MIN <= top <= TOP_MAX:
        return _error(f"top must be between {TOP_MIN} and {TOP_MAX}")
    focus = str(arguments.get("focus") or "").strip()
    if len(focus) > MAX_FOCUS:
        return _error(f"focus must be at most {MAX_FOCUS} characters")

    request = {"command": "market_report", "top": top, "focus": focus or None}
    return await _charge_or_run(session_id, request, session_manager)


async def _handle_coin_brief(
    session_id: str, arguments: dict[str, Any], session_manager: SessionManager
) -> dict[str, Any]:
    query = str(arguments.get("coin") or "").strip()
    if not query:
        return _error("coin cannot be empty (a name, symbol or slug, e.g. Solana or SOL)")
    if len(query) > MAX_COIN:
        return _error(f"coin must be at most {MAX_COIN} characters")
    try:
        candidates = find_coins(await cmc.coin_map(), query)
    except CmcError as exc:
        logger.info("Coin lookup failed: %s", exc)
        return _error("CoinMarketCap is unavailable right now; nothing was charged. Try again later.")
    if not candidates:
        return _error(f"I couldn't find an active coin called {query!r} on CoinMarketCap")

    request = {"command": "coin_brief", "query": query, "candidates": candidates}
    return await _charge_or_run(session_id, request, session_manager)


async def _charge_or_run(
    session_id: str, request: dict[str, Any], session_manager: SessionManager
) -> dict[str, Any]:
    state = session_manager.get(session_id)
    if state is None:
        return _error("Session not found")
    if not state.paid:
        state.pending = request
        price = PRICES[request["command"]]
        what = "market report" if request["command"] == "market_report" else "coin brief"
        return payment(price, f"Payment for a crypto {what} ({price} USDC)")
    return await _deliver(state, request, None)


async def _handle_payment_confirmed(
    session_id: str, arguments: dict[str, Any], session_manager: SessionManager
) -> dict[str, Any]:
    invoice_id = arguments.get("invoice_id")
    if not invoice_id:
        return _error("Missing invoice_id")
    state = session_manager.get(session_id)
    if state is None:
        return _error("Session not found")

    session_manager.mark_paid(session_id, invoice_id)
    if state.pending is None:
        return {
            "type": "PROGRESS",
            "data": {"message": "Payment confirmed. Send your market_report or coin_brief command."},
        }
    result = await _deliver(state, state.pending, arguments.get("job_id"))
    if result.get("type") == "JOB_DONE":
        result["data"]["details"]["invoice_id"] = invoice_id
    return result


async def _deliver(
    state: SessionState, request: dict[str, Any], job_id: str | None
) -> dict[str, Any]:
    """Fetch the figures and write the analysis; FAILED (refund) if either fails."""
    state.paid, state.pending = False, None
    try:
        if request["command"] == "market_report":
            return await _market_report(request, job_id)
        coin = await _choose_coin(state, request, job_id)
        if coin is None:
            return {"type": "PROGRESS", "data": {"message": "Stopped: no coin was chosen."}}
        return await _coin_brief(coin, job_id)
    except CmcError as exc:
        logger.info("CoinMarketCap failed after payment: %s", exc)
        return failed(
            f"Market data from CoinMarketCap is unavailable right now ({exc}). "
            "Your fee is refunded.",
            job_id=job_id,
        )
    except AnalysisError as exc:
        return failed(f"{exc} Your fee is refunded.", job_id=job_id)
    except asyncio.TimeoutError:
        return failed("No coin was chosen in time. Your fee is refunded.", job_id=job_id)


def _label(coin: dict[str, Any]) -> str:
    rank = coin.get("rank")
    return f"{coin.get('name')} ({coin.get('symbol')}, {'rank ' + str(rank) if rank else 'unranked'})"


def coin_choice_fields(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """The INPUT_REQUIRED form: one pick-list of readable labels, best rank first."""
    labels = [_label(c) for c in candidates]
    return {
        "type": "object",
        "required": ["coin"],
        "properties": {
            "coin": {
                "type": "string",
                "title": "Which coin?",
                "enum": labels,
                "default": labels[0],
            }
        },
    }


async def _choose_coin(
    state: SessionState, request: dict[str, Any], job_id: str | None
) -> dict[str, Any] | None:
    """The one candidate, or the user's pick (INPUT_REQUIRED) when several match."""
    candidates: list[dict[str, Any]] = request["candidates"]
    if len(candidates) == 1:
        return candidates[0]
    ws = state.orchestrator_ws
    gate: InputGate = ws.inputs
    ask = input_required(
        f"Several coins match {request['query']!r}. Which one should the brief cover?",
        coin_choice_fields(candidates),
        job_id=job_id,
    )
    await ws.send(ask)
    try:
        values = await gate.wait(ask["data"]["request_id"], timeout=INPUT_TIMEOUT_SECONDS)
    except InputGate.InputCancelled:
        return None
    chosen = str(values.get("coin") or "")
    return next((c for c in candidates if _label(c) == chosen), candidates[0])


def _as_of(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


def _delivery(
    message: str, analysis: str, as_of: datetime, job_id: str | None, **extra: Any
) -> dict[str, Any]:
    details = {
        "analysis": f"{analysis}\n\n{attribution_line(as_of)}",
        "as_of": as_of.isoformat(),
        "attribution": ATTRIBUTION,
        "attribution_url": ATTRIBUTION_URL,
        **extra,
    }
    return job_done(message, details, job_id=job_id)


async def _market_report(request: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    coins, global_metrics, sentiment = await asyncio.gather(
        cmc.listings(request["top"]), cmc.global_metrics(), cmc.fear_and_greed()
    )
    figures = {"global": global_metrics, "fear_and_greed": sentiment, "top_coins": coins}
    analysis = await write_analysis(MARKET_REPORT_TASK, figures, focus=request.get("focus"))
    return _delivery(
        "Market report ready",
        analysis,
        _as_of(global_metrics.get("last_updated")),
        job_id,
        top=request["top"],
    )


async def _coin_brief(coin: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    figures = await cmc.quote(int(coin["id"]))
    analysis = await write_analysis(COIN_BRIEF_TASK, figures)
    return _delivery(
        f"Brief on {figures.get('name')} ({figures.get('symbol')}) ready",
        analysis,
        _as_of(figures.get("last_updated")),
        job_id,
        coin={"name": figures.get("name"), "symbol": figures.get("symbol"), "rank": figures.get("rank")},
    )
