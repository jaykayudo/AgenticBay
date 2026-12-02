"""Paying an invoice from the user's platform wallet (D-26, GAP-UA-01/02, GAP-AUTH-05).

`PaymentAuthorizationService.pay_invoice(user, invoice_id, actor)`:
1. the invoice (locked) is the user's and still open;
2. the user's platform wallet on the invoice's chain (locked) is ACTIVE;
3. limits, in code: `daily_limit` and `per_job_limit` refuse; through an API key
   (EXTERNAL_API_KEY), so do the key's chains and its own per-job and per-day
   limits, counted over the payments made with that key; for the assistant
   (USER_AGENT_LLM), auto-pay off, an amount above `auto_pay_max_per_job` or
   `confirm_above`, or a day over `auto_pay_max_per_day`, returns
   NEEDS_USER_CONFIRMATION and nothing moves;
4. spendable USDC and gas cover it;
5. a PAY_INVOICE transfer to the deposit target, with its ledger hold; the
   invoice's refund address becomes the platform wallet.

It returns SUBMITTED. PAID comes from the matcher when the deposit lands, as for
any payment. The assistant passes only the invoice id: never an amount, an
address or a wallet.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents import Agent
from app.models.api_keys import ApiKey
from app.models.invoices import (
    OPEN_INVOICE_STATUSES,
    Invoice,
    PayerKind,
    RefundAddressSource,
)
from app.models.jobs import Job
from app.models.ledger import LedgerAccountKind, LedgerTxType
from app.models.payments import CustodyWallet
from app.models.transfers import Transfer, TransferKind, TransferStatus
from app.models.users import User
from app.notifications.sender import NotificationSender, session_url
from app.payments.invoices import money
from app.payments.ledger import account, invoice_sub_ref
from app.payments.platform_wallets import WalletError, ensure_can_spend, platform_wallet
from app.payments.transfer_engine import create_transfer


class PaymentActor(enum.StrEnum):
    """Who asked for the payment: the assistant, the user in the app, or an API client."""

    USER_AGENT_LLM = "USER_AGENT_LLM"  # the assistant's pay_invoice tool
    USER_UI = "USER_UI"  # the user confirmed in the app
    EXTERNAL_API_KEY = "EXTERNAL_API_KEY"  # an API client (the key's limits apply too)


class PayStatus(enum.StrEnum):
    """Started, or waiting for the user to confirm."""

    SUBMITTED = "SUBMITTED"
    NEEDS_USER_CONFIRMATION = "NEEDS_USER_CONFIRMATION"


@dataclass(frozen=True)
class PayResult:
    """What `pay_invoice` did."""

    status: PayStatus
    amount: str
    token: str
    transfer_id: uuid.UUID | None = None
    reason: str | None = None


class PaymentError(WalletError):
    """The payment is refused (not just waiting for the user)."""


# Money already sent towards the user's invoices (not cancelled) counts against limits.
_COUNTED = (
    TransferStatus.PENDING,
    TransferStatus.SUBMITTING,
    TransferStatus.SUBMITTED,
    TransferStatus.CONFIRMED,
    TransferStatus.HELD,
    TransferStatus.FAILED,
)


def _usdc(invoice: Invoice, amount_base: int) -> Decimal:
    return Decimal(money(invoice, amount_base))


class PaymentAuthorizationService:
    """Authorizes and starts payments from platform wallets."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def pay_invoice(
        self,
        user: User,
        invoice_id: uuid.UUID,
        actor: PaymentActor,
        *,
        api_key: ApiKey | None = None,
    ) -> PayResult:
        """Pay what the invoice still needs, if the limits allow (see the module doc).

        `api_key` is the key an EXTERNAL_API_KEY payment came through."""
        invoice = await self.db.get(
            Invoice, invoice_id, with_for_update=True, populate_existing=True
        )
        if invoice is None or invoice.user_id != user.id:
            raise PaymentError("NOT_FOUND", "Invoice not found.", 404)
        if invoice.status not in OPEN_INVOICE_STATUSES:
            raise PaymentError(
                "INVOICE_NOT_OPEN", f"The invoice is {invoice.status.value}; it can't be paid."
            )
        in_flight = await self.db.scalar(
            select(Transfer).where(
                Transfer.invoice_id == invoice.id,
                Transfer.kind == TransferKind.PAY_INVOICE,
                Transfer.status.in_(
                    (TransferStatus.PENDING, TransferStatus.SUBMITTING, TransferStatus.SUBMITTED)
                ),
            )
        )
        if in_flight is not None:  # paying twice is a no-op
            return PayResult(
                PayStatus.SUBMITTED,
                money(invoice, in_flight.amount_base),
                invoice.token,
                in_flight.id,
            )
        remaining = int(invoice.total_base) - int(invoice.received_base)
        if remaining <= 0:
            raise PaymentError("INVOICE_NOT_OPEN", "Nothing is left to pay on this invoice.")
        wallet = await platform_wallet(self.db, user.id, invoice.chain, lock=True)
        if wallet is None:
            raise PaymentError(
                "NO_PLATFORM_WALLET",
                f"You have no {invoice.chain.value} platform wallet; create and fund one, or "
                "pay from your own wallet.",
            )
        amount = _usdc(invoice, remaining)
        await self._check_limits(user, invoice, amount)
        if api_key is not None:
            await self._check_key_limits(api_key, invoice, amount)
        needs = self._needs_confirmation(user, amount, actor)
        if needs is None:
            needs = await self._auto_pay_daily(user, invoice, remaining, actor)
        if needs is not None:
            await self._ask_user(user, invoice, amount)
            return PayResult(
                PayStatus.NEEDS_USER_CONFIRMATION, str(amount), invoice.token, reason=needs
            )
        await ensure_can_spend(self.db, wallet, remaining)
        transfer = await self._send(user, invoice, wallet.custody_wallet, remaining)
        if api_key is not None:
            transfer.api_key_id = api_key.id
            await self.db.flush()
        return PayResult(PayStatus.SUBMITTED, str(amount), invoice.token, transfer.id)

    async def _paid_since(
        self,
        user: User,
        since: datetime | None,
        job_id: uuid.UUID | None,
        api_key_id: uuid.UUID | None = None,
    ) -> int:
        stmt = select(func.coalesce(func.sum(Transfer.amount_base), 0)).where(
            Transfer.user_id == user.id,
            Transfer.kind == TransferKind.PAY_INVOICE,
            Transfer.status.in_(_COUNTED),
        )
        if api_key_id is not None:
            stmt = stmt.where(Transfer.api_key_id == api_key_id)
        if since is not None:
            stmt = stmt.where(Transfer.created_at >= since)
        if job_id is not None:
            stmt = stmt.where(Transfer.job_id == job_id)
        return int(await self.db.scalar(stmt) or 0)

    async def _check_limits(self, user: User, invoice: Invoice, amount: Decimal) -> None:
        if user.per_job_limit is not None:
            spent = await self._paid_since(user, None, invoice.job_id)
            if _usdc(invoice, spent) + amount > user.per_job_limit:
                raise PaymentError(
                    "PER_JOB_LIMIT",
                    f"Paying {amount} {invoice.token} would exceed your per-job limit of "
                    f"{user.per_job_limit}.",
                )
        if user.daily_limit is not None:
            today = await self._paid_since(user, datetime.now(UTC) - timedelta(days=1), None)
            if _usdc(invoice, today) + amount > user.daily_limit:
                raise PaymentError(
                    "DAILY_LIMIT",
                    f"Paying {amount} {invoice.token} would exceed your daily limit of "
                    f"{user.daily_limit}.",
                )

    async def _check_key_limits(self, key: ApiKey, invoice: Invoice, amount: Decimal) -> None:
        if key.allowed_chains and invoice.chain.value not in key.allowed_chains:
            raise PaymentError(
                "CHAIN_NOT_ALLOWED",
                f"This API key can't pay on {invoice.chain.value}.",
                403,
            )
        user = await self.db.get(User, key.user_id)
        assert user is not None
        if key.spend_limit_per_job is not None:
            spent = await self._paid_since(user, None, invoice.job_id, key.id)
            if _usdc(invoice, spent) + amount > key.spend_limit_per_job:
                raise PaymentError(
                    "KEY_PER_JOB_LIMIT",
                    f"Paying {amount} {invoice.token} would exceed this API key's per-job "
                    f"limit of {key.spend_limit_per_job}.",
                )
        if key.spend_limit_per_day is not None:
            since = datetime.now(UTC) - timedelta(days=1)
            today = await self._paid_since(user, since, None, key.id)
            if _usdc(invoice, today) + amount > key.spend_limit_per_day:
                raise PaymentError(
                    "KEY_DAILY_LIMIT",
                    f"Paying {amount} {invoice.token} would exceed this API key's daily "
                    f"limit of {key.spend_limit_per_day}.",
                )

    @staticmethod
    def _needs_confirmation(user: User, amount: Decimal, actor: PaymentActor) -> str | None:
        if actor != PaymentActor.USER_AGENT_LLM:
            return None
        if not user.auto_pay_enabled:
            return "Auto-pay is off: the user confirms every payment."
        if user.auto_pay_max_per_job is not None and amount > user.auto_pay_max_per_job:
            return f"Above the auto-pay limit per job ({user.auto_pay_max_per_job})."
        if user.confirm_above is not None and amount > user.confirm_above:
            return f"Above the confirmation threshold ({user.confirm_above})."
        return None

    async def _auto_pay_daily(
        self, user: User, invoice: Invoice, remaining: int, actor: PaymentActor
    ) -> str | None:
        if actor != PaymentActor.USER_AGENT_LLM or user.auto_pay_max_per_day is None:
            return None
        today = await self._paid_since(user, datetime.now(UTC) - timedelta(days=1), None)
        if _usdc(invoice, today + remaining) > user.auto_pay_max_per_day:
            return f"Above the auto-pay limit per day ({user.auto_pay_max_per_day})."
        return None

    async def _ask_user(self, user: User, invoice: Invoice, amount: Decimal) -> None:
        job = await self.db.get(Job, invoice.job_id)
        agent = await self.db.get(Agent, invoice.agent_id)
        NotificationSender(self.db).payment_needs_confirmation(
            user.id,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            seq=job.seq if job else 0,
            agent_name=agent.name if agent else "The agent",
            chain=invoice.chain.value,
            token=invoice.token,
            amount=str(amount),
            session_url=session_url(invoice.session_id),
        )

    async def _send(
        self, user: User, invoice: Invoice, source: CustodyWallet, remaining: int
    ) -> Transfer:
        target = invoice.deposit_target
        assert target is not None
        token = invoice.token
        from_account = await account(
            self.db,
            chain=invoice.chain,
            token=token,
            address=source.address,
            kind=LedgerAccountKind.CUSTODIAL,
            custody_wallet_id=source.id,
            user_id=user.id,
        )
        escrow = await account(
            self.db,
            chain=invoice.chain,
            token=token,
            address=target.address,
            sub_ref=invoice_sub_ref(invoice.id),
            kind=LedgerAccountKind.CUSTODIAL,
            invoice_id=invoice.id,
        )
        transfer = await create_transfer(
            self.db,
            kind=TransferKind.PAY_INVOICE,
            source=source,
            token=token,
            to_address=target.address,
            to_ref=target.to_ref,
            amount_base=remaining,
            idempotency_key=f"pay:{invoice.id}:{uuid.uuid4()}",
            ledger_type=LedgerTxType.INVOICE_PAYMENT,
            from_account=from_account,
            to_account=escrow,
            invoice_id=invoice.id,
            job_id=invoice.job_id,
            user_id=user.id,
        )
        invoice.refund_address = source.address
        invoice.refund_address_source = RefundAddressSource.PLATFORM_WALLET
        invoice.payer_kind = PayerKind.PLATFORM_WALLET
        await self.db.flush()
        return transfer


__all__ = [
    "PayResult",
    "PayStatus",
    "PaymentActor",
    "PaymentAuthorizationService",
    "PaymentError",
]
