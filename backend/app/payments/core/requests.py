"""Payment requests: what a payer's wallet needs to pay one invoice."""

from __future__ import annotations

from urllib.parse import urlencode

from app.payments.core.config import ChainConfig
from app.payments.core.encoding import stellar_muxed_address
from app.payments.core.enums import Chain
from app.payments.core.money import Money, format_amount
from app.payments.core.types import DepositTarget, PaymentRequest

_TRANSFER_SELECTOR = "a9059cbb"  # keccak("transfer(address,uint256)")[:4]


def erc20_transfer_calldata(to: str, amount_base: int) -> str:
    """`transfer(to, amount)` ABI-encoded, as a connected wallet's transaction data."""
    return (
        "0x"
        + _TRANSFER_SELECTOR
        + to.lower().removeprefix("0x").rjust(64, "0")
        + format(amount_base, "x").rjust(64, "0")
    )


def build_payment_request(
    config: ChainConfig, target: DepositTarget, money: Money
) -> PaymentRequest:
    """A URI per chain convention (EIP-681, Solana Pay, SEP-7) plus the parts."""
    amount = format_amount(money)
    token = money.token
    extra: dict[str, str] = {}
    if config.chain == Chain.ARC:
        uri = f"ethereum:{token.address}/transfer?" + urlencode(
            {"address": target.address, "uint256": str(money.amount_base)}
        )
        # What a connected EVM wallet sends: ERC-20 transfer(to, amount) to the token
        extra = {
            "to": token.address or "",
            "data": erc20_transfer_calldata(target.address, money.amount_base),
            "value": "0",
        }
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
            # SEP-7 with G + memo id: every wallet and exchange can pay it (R-09);
            # the muxed M… address of the same id is offered beside it
            query |= {"memo": target.to_ref, "memo_type": "MEMO_ID"}
            extra = {
                "muxed_address": stellar_muxed_address(target.address, int(target.to_ref)),
                "memo": target.to_ref,
                "memo_type": "MEMO_ID",
            }
        uri = "web+stellar:pay?" + urlencode(query)
    return PaymentRequest(
        chain=config.chain,
        uri=uri,
        address=target.address,
        to_ref=target.to_ref,
        amount=amount,
        token=token.symbol.value,
        extra=extra,
    )
