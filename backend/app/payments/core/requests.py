"""Payment requests: what a payer's wallet needs to pay one invoice."""

from __future__ import annotations

from urllib.parse import urlencode

from app.payments.core.config import ChainConfig
from app.payments.core.enums import Chain
from app.payments.core.money import Money, format_amount
from app.payments.core.types import DepositTarget, PaymentRequest


def build_payment_request(
    config: ChainConfig, target: DepositTarget, money: Money
) -> PaymentRequest:
    """A URI per chain convention (EIP-681, Solana Pay, SEP-7) plus the parts."""
    amount = format_amount(money)
    token = money.token
    if config.chain == Chain.ARC:
        uri = f"ethereum:{token.address}/transfer?" + urlencode(
            {"address": target.address, "uint256": str(money.amount_base)}
        )
    elif config.chain == Chain.SOLANA:
        query = {"amount": amount, "spl-token": token.address or ""}
        if target.to_ref:
            query["memo"] = target.to_ref
        uri = f"solana:{target.address}?" + urlencode(query)
    else:
        query = {
            "destination": target.address,
            "amount": amount,
            "asset_code": token.symbol.value,
            "asset_issuer": token.address or "",
        }
        if target.to_ref:
            query |= {"memo": target.to_ref, "memo_type": "MEMO_ID"}
        uri = "web+stellar:pay?" + urlencode(query)
    return PaymentRequest(
        chain=config.chain,
        uri=uri,
        address=target.address,
        to_ref=target.to_ref,
        amount=amount,
        token=token.symbol.value,
    )
