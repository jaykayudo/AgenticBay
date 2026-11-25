"""A simulated purchase for the funded `buy_dataset` action.

A real funded agent would spend the released principal here (buy the dataset, place
the order, make the trade) and keep the receipts. This one pretends: the dataset
costs whatever reached the payout address, and the receipt is made up.
"""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from .agentic_protocol import spend_item


class PurchaseError(ValueError):
    """The purchase request is invalid."""


def validate_purchase(arguments: dict[str, Any], max_principal: str) -> dict[str, str]:
    """`{"dataset", "budget"}`: what to buy and the principal the user commits."""
    dataset = str(arguments.get("dataset", "")).strip()
    if not dataset:
        raise PurchaseError("dataset is required (a name or a URL of what to buy)")
    if len(dataset) > 300:
        raise PurchaseError("dataset must be at most 300 characters")
    raw = str(arguments.get("budget", "")).strip()
    try:
        budget = Decimal(raw)
    except InvalidOperation as exc:
        raise PurchaseError("budget must be a decimal amount of USDC, e.g. 25.00") from exc
    if budget <= 0:
        raise PurchaseError("budget must be above 0")
    if budget > Decimal(max_principal):
        raise PurchaseError(f"budget can be at most {max_principal} USDC")
    return {"dataset": dataset, "budget": format(budget.normalize(), "f")}


def simulate_purchase(dataset: str, released: dict[str, Any]) -> dict[str, Any]:
    """Spend what was released on the dataset; returns the order and its spend report."""
    order_id = f"ord_{uuid.uuid4().hex[:12]}"
    spent = str(released.get("amount", "0"))
    return {
        "order_id": order_id,
        "dataset": dataset,
        "spent": spent,
        "token": released.get("token", "USDC"),
        "download_url": f"https://datasets.example.com/{order_id}.csv",
        "spend_report": [
            spend_item(
                f"Dataset: {dataset}",
                spent,
                receipt_url=f"https://datasets.example.com/receipts/{order_id}",
            )
        ],
    }
