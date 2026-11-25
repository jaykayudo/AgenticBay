"""User wallet routes: disabled until Phase 8 rebuilds them on user platform wallets.

Sign-up no longer creates a Circle wallet (D-38), so there is nothing to show yet.
Every route answers 501 Not Implemented with the same explanation.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

router = APIRouter(prefix="/wallet", tags=["wallet"])

_DETAIL = "User wallets return in Phase 8 (platform wallets on the chain layer)."


def _not_yet() -> HTTPException:
    return HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=_DETAIL)


@router.get("/balance")
async def get_balance() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.get("/address")
async def get_wallet_address() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.post("/deposit")
async def initiate_deposit() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.post("/withdraw")
async def initiate_withdrawal() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.get("/transactions")
async def list_transactions() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.get("/transactions/{tx_id}")
async def get_transaction(tx_id: str) -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.get("/earnings")
async def get_earnings() -> None:
    """Not available until Phase 8."""
    raise _not_yet()


@router.get("/escrow")
async def get_active_escrow() -> None:
    """Not available until Phase 8."""
    raise _not_yet()
