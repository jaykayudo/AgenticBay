"""Dev routes for the simulated chain (D-59): mounted only in LOCAL and DEMO.

- deposit: an external payer sends tokens (confirms after `sim.confirm_delay_seconds`)
- fund: a faucet top-up of native or USDC (immediate)
- trustline: the Stellar activation step (USDC) for an existing account
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.caller import get_caller_user
from app.api.deps import get_session
from app.api.routing import CommittingRoute
from app.models.users import User
from app.payments.core.addresses import AddressFormatError, normalize_address
from app.payments.core.enums import Chain, TokenSymbol
from app.payments.core.money import MoneyError, format_amount, parse_amount
from app.payments.providers.simulated import state
from app.payments.providers.simulated.provider import address_for
from app.payments.registry import chain_config

router = APIRouter(route_class=CommittingRoute, prefix="/dev/simulate", tags=["dev"])


class DepositRequest(BaseModel):
    """An external payment to simulate."""

    chain: Chain
    token: TokenSymbol = TokenSymbol.USDC
    to_address: str
    to_ref: str = ""
    amount: str = Field(description="Decimal string, e.g. '1.5'")
    from_address: str | None = None
    scenario: str | None = Field(default=None, max_length=64)


class FundRequest(BaseModel):
    """A faucet top-up."""

    chain: Chain
    address: str
    token: TokenSymbol
    amount: str


class TrustlineRequest(BaseModel):
    """A Stellar trustline to open."""

    chain: Chain = Chain.STELLAR
    address: str
    token: TokenSymbol = TokenSymbol.USDC


def _address(chain: Chain, address: str) -> str:
    try:
        return normalize_address(chain, address)
    except AddressFormatError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _money(chain: Chain, symbol: TokenSymbol, amount: str) -> tuple[str, int]:
    config = chain_config(chain)
    try:
        money = parse_amount(amount, config.token(symbol))
    except (MoneyError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return format_amount(money), money.amount_base


@router.post("/deposit")
async def simulate_deposit(
    payload: DepositRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """An external payer sends tokens to an address (for example an invoice's escrow)."""
    to_address = _address(payload.chain, payload.to_address)
    amount_text, amount = _money(payload.chain, payload.token, payload.amount)
    sender = (
        _address(payload.chain, payload.from_address)
        if payload.from_address
        else address_for(payload.chain, os.urandom(64 if payload.chain == Chain.ARC else 32))
    )
    transfer = await state.record_transfer(
        db,
        chain=payload.chain,
        from_address=sender,
        to_address=to_address,
        to_ref=payload.to_ref,
        token=payload.token.value,
        amount=amount,
        external=True,
        created_by=user.id,
        scenario=payload.scenario,
    )
    await db.commit()
    return {
        "transferId": str(transfer.id),
        "txHash": transfer.tx_hash,
        "status": transfer.status.value,
        "amount": amount_text,
        "token": payload.token.value,
    }


@router.post("/fund")
async def simulate_fund(
    payload: FundRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Top up a balance at once (opens the token account / Solana ATA if needed)."""
    del user
    address = _address(payload.chain, payload.address)
    amount_text, amount = _money(payload.chain, payload.token, payload.amount)
    await state.fund(db, payload.chain, address, payload.token.value, amount)
    await db.commit()
    return {"address": address, "token": payload.token.value, "funded": amount_text}


@router.post("/trustline")
async def simulate_trustline(
    payload: TrustlineRequest,
    user: User = Depends(get_caller_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Open a USDC trustline on an existing (XLM-funded) Stellar account."""
    del user
    if payload.chain != Chain.STELLAR:
        raise HTTPException(status_code=422, detail="Trustlines are a Stellar step.")
    address = _address(payload.chain, payload.address)
    native = await state.balance_row(db, payload.chain, address, TokenSymbol.XLM.value)
    if native is None or int(native.balance_base) <= 0:
        raise HTTPException(status_code=409, detail="Fund the account with XLM first.")
    await state.balance_row(db, payload.chain, address, payload.token.value, create=True)
    await db.commit()
    return {"address": address, "trustline": payload.token.value}
