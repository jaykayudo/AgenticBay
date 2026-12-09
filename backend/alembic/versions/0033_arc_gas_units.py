"""Arc native USDC in the 6-decimal units balances use (GAP-PAY-19, Phase 20 task 0)

Arc's native gas USDC (18 decimals) and its USDC ERC-20 (6) are one balance, kept in
the payment token's units. The simulated faucet funded GAS wallets in 18-decimal units
(1000 USDC as 10**21 base units), so those amounts landed in 6-decimal rows as 10**15
USDC. A 6-decimal amount of 10**18 base units would be 10**12 USDC, so anything that
large on Arc USDC can only be the mix-up: it is divided by 10**12 (truncating), then the
ledger balances of the Arc USDC accounts are recomputed from their confirmed entries.

Data only; no schema change. Downgrade is a no-op (the old values were wrong).

Revision ID: 0033_arc_gas_units
Revises: 0032_external_api_keys
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0033_arc_gas_units"
down_revision: str | None = "0032_external_api_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

THRESHOLD = "1000000000000000000"  # 10**18 base units of a 6-decimal token: impossible
SCALE = "1000000000000"  # 10**12 = 10**(18 - 6)


def _rescale(column: str) -> str:
    # Toward zero, keeping the sign (ledger entries are signed)
    return f"sign({column}) * div(abs({column}), {SCALE})"


def upgrade() -> None:
    arc_usdc = "chain::text = 'ARC' AND token = 'USDC'"
    op.execute(
        f"UPDATE sim_balances SET balance_base = {_rescale('balance_base')} "
        f"WHERE {arc_usdc} AND abs(balance_base) >= {THRESHOLD}"
    )
    op.execute(
        f"UPDATE sim_transfers SET amount_base = {_rescale('amount_base')} "
        f"WHERE {arc_usdc} AND abs(amount_base) >= {THRESHOLD}"
    )
    op.execute(
        f"UPDATE chain_deposits SET amount_base = {_rescale('amount_base')} "
        f"WHERE {arc_usdc} AND abs(amount_base) >= {THRESHOLD}"
    )
    op.execute(
        f"UPDATE custody_wallet_balances b SET balance_base = {_rescale('b.balance_base')} "
        "FROM custody_wallets w WHERE w.id = b.custody_wallet_id "
        f"AND w.chain::text = 'ARC' AND b.token = 'USDC' AND abs(b.balance_base) >= {THRESHOLD}"
    )
    op.execute(
        f"UPDATE ledger_entries e SET amount_base = {_rescale('e.amount_base')} "
        "FROM ledger_accounts a WHERE a.id = e.account_id "
        f"AND a.chain::text = 'ARC' AND a.token = 'USDC' AND abs(e.amount_base) >= {THRESHOLD}"
    )
    # Cached balances of the Arc USDC accounts, from their confirmed entries
    op.execute(
        "UPDATE ledger_accounts a SET balance_base = COALESCE(("
        "SELECT sum(e.amount_base) FROM ledger_entries e "
        "JOIN ledger_transactions t ON t.id = e.transaction_id "
        "WHERE e.account_id = a.id AND t.status::text = 'CONFIRMED'), 0) "
        "WHERE a.chain::text = 'ARC' AND a.token = 'USDC'"
    )


def downgrade() -> None:
    """Nothing to restore: the rescaled values were wrong."""
