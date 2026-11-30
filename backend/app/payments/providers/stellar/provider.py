"""Stellar on our own keys and Horizon (ProviderKind.STELLAR_LOCAL, Phase 11).

- **Keys** stay in the KeyManager (D-58): an envelope's hash is signed there and
  the signature attached with the account's hint; no secret reaches this module.
- **Transfers** are one payment (or `changeTrust`) per envelope. The envelope is
  signed and **committed to `stellar_transactions` before it is submitted**. A retry
  with the same key first asks Horizon for that hash and resubmits the same
  envelope only if Horizon doesn't have it: its fixed sequence number means it can't
  apply twice. Only an envelope rejected before any ledger (bad sequence, …) is
  DEAD and replaced by a new one. The transfer engine sends one transfer per source
  account at a time, so sequence numbers don't clash.
- **Gas:** with a `fee_payer` (the GAS account, for escrow and FEES sends) the
  envelope is wrapped in a fee bump paid by it, so the sender only needs its reserve.
- **Accounts** we open (escrow, FEES, GAS) are funded by friendbot (LOCAL, TESTNET)
  or by the GAS account (`create_account`), then trust USDC. A user platform wallet
  is opened by the user's XLM; its trustline is a TRUSTLINE transfer (D-38).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk import (
    Account,
    Asset,
    DecoratedSignature,
    FeeBumpTransactionEnvelope,
    Keypair,
    TransactionBuilder,
    TransactionEnvelope,
)

from app.core.config import settings
from app.models.payments import (
    CustodyWallet,
    KeyAlgorithm,
    PlatformWallet,
    PlatformWalletPurpose,
    StellarCustodyWallet,
    StellarTransaction,
    StellarTxStatus,
)
from app.payments.core.addresses import AddressService
from app.payments.core.config import ChainConfig
from app.payments.core.encoding import stellar_address
from app.payments.core.enums import Chain, ProviderKind, TransferState
from app.payments.core.escrow import strategy_for
from app.payments.core.gateway import PaymentGateway
from app.payments.core.money import Money, format_amount, parse_amount
from app.payments.core.tokens import TokenRef
from app.payments.core.transfers import TransferService
from app.payments.core.types import (
    CustodyWalletRef,
    Readiness,
    TransferRef,
    TransferStatus,
    not_ready,
    ready,
)
from app.payments.core.wallets import WalletProvider
from app.payments.keys.base import KeyManager
from app.payments.providers.stellar.horizon import HorizonClient, HorizonError

logger = logging.getLogger(__name__)

# Rejections before any ledger: the envelope can never apply, so a new one is built
DEAD_CODES = frozenset(
    {
        "tx_bad_seq",
        "tx_too_early",
        "tx_too_late",
        "tx_bad_auth",
        "tx_bad_auth_extra",
        "tx_insufficient_fee",
        "tx_insufficient_balance",
        "tx_no_source_account",
        "tx_bad_sponsorship",
        "tx_malformed",
    }
)


class StellarError(RuntimeError):
    """A Stellar operation couldn't be done (the message says why)."""


def asset_of(token: TokenRef) -> Asset:
    """The SDK asset of a token (XLM is native)."""
    if token.native:
        return Asset.native()
    if not token.address:
        raise StellarError(f"{token.symbol} has no issuer configured (STELLAR_USDC_ISSUER?)")
    return Asset(token.symbol.value, token.address)


def horizon_for(config: ChainConfig) -> HorizonClient:
    """The chain's Horizon client."""
    if not config.endpoints.horizon_url:
        raise StellarError("STELLAR_HORIZON_URL isn't set for this mode")
    return HorizonClient(config.endpoints.horizon_url, friendbot_url=config.endpoints.friendbot_url)


class StellarSigner:
    """Builds, signs (through the KeyManager) and submits envelopes."""

    def __init__(self, config: ChainConfig, keys: KeyManager, horizon: HorizonClient) -> None:
        self.config = config
        self.keys = keys
        self.horizon = horizon

    async def key_for(self, db: AsyncSession, custody_wallet_id: uuid.UUID) -> uuid.UUID:
        """The managed key behind a Stellar custody wallet."""
        row = await db.get(StellarCustodyWallet, custody_wallet_id)
        if row is None:
            raise StellarError(f"custody wallet {custody_wallet_id} isn't a Stellar wallet")
        return row.key_ref

    async def sign(
        self,
        db: AsyncSession,
        envelope: TransactionEnvelope | FeeBumpTransactionEnvelope,
        key_id: uuid.UUID,
        address: str,
    ) -> None:
        """Sign the envelope's hash with the managed key; attach it with the hint."""
        signature = await self.keys.sign(db, key_id, envelope.hash())
        hint = Keypair.from_public_key(address).signature_hint()
        envelope.signatures.append(DecoratedSignature(hint, signature))

    async def build_with_key(
        self,
        db: AsyncSession,
        address: str,
        key_id: uuid.UUID,
        add_operations: Any,
        *,
        memo_id: int | None = None,
        memo_text: str | None = None,
    ) -> TransactionEnvelope:
        """One transaction from `address` at its next sequence, signed with `key_id`."""
        account = await self.horizon.account(address)
        if account is None:
            raise StellarError(f"the Stellar account {address} doesn't exist yet")
        builder = TransactionBuilder(
            Account(address, int(account["sequence"])),
            network_passphrase=self.config.network_id,
            base_fee=settings.STELLAR_BASE_FEE,
        )
        add_operations(builder)
        if memo_id is not None:
            builder.add_id_memo(memo_id)
        elif memo_text:
            builder.add_text_memo(memo_text)
        builder.add_time_bounds(0, 0)  # no expiry: a stored envelope stays resubmittable
        inner = builder.build()
        await self.sign(db, inner, key_id, address)
        return inner

    async def build(
        self,
        db: AsyncSession,
        source: CustodyWalletRef,
        add_operations: Any,
        *,
        memo_id: int | None = None,
        memo_text: str | None = None,
        fee_payer: CustodyWalletRef | None = None,
    ) -> tuple[TransactionEnvelope | FeeBumpTransactionEnvelope, TransactionEnvelope, int]:
        """A signed envelope (fee-bumped when `fee_payer` is another account), the
        inner transaction, and its sequence number."""
        inner = await self.build_with_key(
            db,
            source.address,
            await self.key_for(db, source.id),
            add_operations,
            memo_id=memo_id,
            memo_text=memo_text,
        )
        if fee_payer is None or fee_payer.address == source.address:
            return inner, inner, inner.transaction.sequence
        bumped = TransactionBuilder.build_fee_bump_transaction(
            fee_source=fee_payer.address,
            base_fee=settings.STELLAR_BASE_FEE,
            inner_transaction_envelope=inner,
            network_passphrase=self.config.network_id,
        )
        await self.sign(db, bumped, await self.key_for(db, fee_payer.id), fee_payer.address)
        return bumped, inner, inner.transaction.sequence

    async def submit_now(
        self, db: AsyncSession, source: CustodyWalletRef, add_operations: Any
    ) -> dict[str, Any]:
        """Build, sign and submit at once (bootstrap only: nothing is stored)."""
        envelope, _, _ = await self.build(db, source, add_operations)
        return await self.horizon.submit(envelope.to_xdr())


class StellarWallets(WalletProvider):
    """Accounts on our managed keys; the ones we open trust USDC from the start."""

    def __init__(self, config: ChainConfig, keys: KeyManager, horizon: HorizonClient) -> None:
        self.config = config
        self.keys = keys
        self.horizon = horizon
        self.signer = StellarSigner(config, keys, horizon)

    async def create_wallet(
        self, db: AsyncSession, *, label: str, open_accounts: bool = True
    ) -> CustodyWalletRef:
        """A new keypair and its custody rows; with `open_accounts`, the account is
        created on the network and trusts USDC (a user wallet waits for the user)."""
        key = await self.keys.create_key(db, f"stellar:{label}", KeyAlgorithm.ED25519)
        address = stellar_address(key.public_key)
        wallet = CustodyWallet(
            chain=Chain.STELLAR, provider=ProviderKind.STELLAR_LOCAL, address=address, label=label
        )
        db.add(wallet)
        await db.flush()
        db.add(StellarCustodyWallet(custody_wallet_id=wallet.id, key_ref=key.id, trustlines={}))
        await db.flush()
        ref = CustodyWalletRef(wallet.id, Chain.STELLAR, ProviderKind.STELLAR_LOCAL, address)
        if open_accounts:
            try:
                await self.ensure_open(db, ref)
            except (StellarError, HorizonError) as exc:
                logger.warning(
                    "Stellar account %s (%s) isn't open yet: %s. Fund it with XLM, then run "
                    "`app.cli stellar open-accounts`.",
                    address,
                    label,
                    exc,
                )
        return ref

    async def ensure_open(self, db: AsyncSession, ref: CustodyWalletRef) -> None:
        """The account exists (friendbot, or `create_account` from GAS) and trusts USDC."""
        account = await self.horizon.account(ref.address)
        if account is None:
            if self.horizon.friendbot_url:
                await self.horizon.fund(ref.address)
            else:
                await self._create_from_gas(db, ref)
            account = await self.horizon.account(ref.address)
            if account is None:
                raise StellarError(f"{ref.address} still doesn't exist after funding")
        usdc = self.config.usdc
        if not any(_is_asset(b, usdc) for b in account.get("balances", [])):
            await self.signer.submit_now(
                db, ref, lambda builder: builder.append_change_trust_op(asset_of(usdc))
            )
        row = await db.get(StellarCustodyWallet, ref.id)
        if row is not None:
            row.trustlines = {**(row.trustlines or {}), usdc.symbol.value: usdc.address}
            await db.flush()

    async def _create_from_gas(self, db: AsyncSession, ref: CustodyWalletRef) -> None:
        gas = await db.scalar(
            select(CustodyWallet)
            .join(PlatformWallet, PlatformWallet.custody_wallet_id == CustodyWallet.id)
            .where(
                PlatformWallet.chain == Chain.STELLAR,
                PlatformWallet.purpose == PlatformWalletPurpose.GAS,
            )
        )
        if gas is None or gas.address == ref.address:
            raise StellarError("no friendbot and no funded GAS account to open it from")
        source = CustodyWalletRef(gas.id, Chain.STELLAR, ProviderKind.STELLAR_LOCAL, gas.address)
        await self.signer.submit_now(
            db,
            source,
            lambda builder: builder.append_create_account_op(
                ref.address, settings.STELLAR_ACCOUNT_STARTING_BALANCE
            ),
        )

    async def get_balances(self, db: AsyncSession, address: str) -> list[Money]:
        """XLM and USDC (our issuer only) from Horizon; nothing if the account is new."""
        del db
        account = await self.horizon.account(address)
        if account is None:
            return []
        out = []
        for balance in account.get("balances", []):
            if balance.get("asset_type") == "native":
                out.append(parse_amount(balance["balance"], self.config.native_token))
            elif _is_asset(balance, self.config.usdc):
                out.append(parse_amount(balance["balance"], self.config.usdc))
        return out


def _is_asset(balance: dict[str, Any], token: TokenRef) -> bool:
    return (
        balance.get("asset_code") == token.symbol.value
        and balance.get("asset_issuer") == token.address
    )


class StellarTransfers(TransferService):
    """Payments and trustlines through stored, signed envelopes (see the module doc)."""

    def __init__(self, config: ChainConfig, keys: KeyManager, horizon: HorizonClient) -> None:
        self.config = config
        self.horizon = horizon
        self.signer = StellarSigner(config, keys, horizon)

    async def _row(self, db: AsyncSession, key: str) -> StellarTransaction | None:
        row: StellarTransaction | None = await db.scalar(
            select(StellarTransaction).where(StellarTransaction.idempotency_key == key)
        )
        return row

    def _ref(self, row: StellarTransaction) -> TransferRef:
        return TransferRef(Chain.STELLAR, str(row.id), row.tx_hash)

    async def send(
        self,
        db: AsyncSession,
        from_wallet: CustodyWalletRef,
        to_address: str,
        to_ref: str,
        money: Money,
        idempotency_key: str,
        fee_payer: CustodyWalletRef | None = None,
    ) -> TransferRef:
        """A payment of `money` to `to_address`. `to_ref` is the memo: a memo id when it
        is digits (escrow muxed ids, exchange deposit ids), else a text memo (FE-31)."""
        amount = format_amount(money)
        asset = asset_of(money.token)
        return await self._execute(
            db,
            idempotency_key,
            from_wallet,
            lambda builder: builder.append_payment_op(to_address, asset, amount),
            memo_id=int(to_ref) if to_ref.isdigit() else None,
            memo_text=to_ref if to_ref and not to_ref.isdigit() else None,
            fee_payer=fee_payer,
        )

    async def open_trustline(
        self, db: AsyncSession, wallet: CustodyWalletRef, token: TokenRef, idempotency_key: str
    ) -> TransferRef:
        """`changeTrust(token)` from the wallet, paid from its own XLM (D-38)."""
        asset = asset_of(token)
        return await self._execute(
            db,
            idempotency_key,
            wallet,
            lambda builder: builder.append_change_trust_op(asset),
        )

    async def _execute(
        self,
        db: AsyncSession,
        key: str,
        source: CustodyWalletRef,
        add_operations: Any,
        *,
        memo_id: int | None = None,
        memo_text: str | None = None,
        fee_payer: CustodyWalletRef | None = None,
    ) -> TransferRef:
        row = await self._row(db, key)
        if row is not None and row.status != StellarTxStatus.DEAD:
            await self._settle_or_resubmit(db, row)
            return self._ref(row)
        envelope, inner, sequence = await self.signer.build(
            db, source, add_operations, memo_id=memo_id, memo_text=memo_text, fee_payer=fee_payer
        )
        if row is None:
            row = StellarTransaction(id=uuid.uuid4(), idempotency_key=key, attempt=1)
            db.add(row)
        else:
            row.attempt += 1
            row.error = None
            row.ledger = None
            row.fee_charged = None
        row.source_address = source.address
        row.fee_source_address = fee_payer.address if envelope is not inner and fee_payer else None
        row.envelope_xdr = envelope.to_xdr()
        row.tx_hash = envelope.hash_hex()
        row.inner_tx_hash = inner.hash_hex()
        row.sequence = sequence
        row.status = StellarTxStatus.SIGNED
        # Durable before the network sees it: a crash after submitting finds it again
        await db.commit()
        await self._submit(db, row)
        return self._ref(row)

    async def _submit(self, db: AsyncSession, row: StellarTransaction) -> None:
        row.submitted_at = datetime.now(UTC)
        try:
            result = await self.horizon.submit(row.envelope_xdr)
        except HorizonError as exc:
            if exc.on_ledger:
                row.status = StellarTxStatus.FAILED
                row.error = exc.describe()
                await db.flush()
                return  # `get` reports it FAILED; the engine decides (hold or retry)
            if exc.transaction_code in DEAD_CODES:
                row.status = StellarTxStatus.DEAD
                row.error = exc.describe()
                await db.commit()
            raise StellarError(f"Horizon refused the transaction: {exc.describe()}") from exc
        self._applied(row, result)
        await db.flush()

    def _applied(self, row: StellarTransaction, result: dict[str, Any]) -> None:
        successful = result.get("successful", True)
        row.status = StellarTxStatus.APPLIED if successful else StellarTxStatus.FAILED
        row.ledger = int(result["ledger"]) if result.get("ledger") is not None else None
        if result.get("fee_charged") is not None:
            row.fee_charged = int(result["fee_charged"])
        if not successful:
            row.error = "failed in the ledger"

    async def _settle_or_resubmit(self, db: AsyncSession, row: StellarTransaction) -> None:
        """A SIGNED envelope: in a ledger already (record it), or not (submit it again)."""
        if row.status != StellarTxStatus.SIGNED:
            return
        found = await self.horizon.transaction(row.tx_hash)
        if found is not None:
            self._applied(row, found)
            await db.flush()
            return
        await self._submit(db, row)

    async def get(self, db: AsyncSession, ref: TransferRef) -> TransferStatus:
        """CONFIRMED once its ledger closed (Stellar has no later finality), with the
        fee the fee source paid; FAILED if it failed in a ledger or can't apply."""
        row = await db.get(StellarTransaction, uuid.UUID(ref.id), populate_existing=True)
        if row is None:
            raise StellarError(f"no Stellar transaction {ref.id}")
        if row.status == StellarTxStatus.SIGNED:
            try:
                await self._settle_or_resubmit(db, row)
            except StellarError as exc:
                logger.warning("Stellar transaction %s not applied yet: %s", row.tx_hash, exc)
        if row.status == StellarTxStatus.APPLIED:
            fee = (
                Money(int(row.fee_charged), self.config.native_token)
                if row.fee_charged is not None
                else None
            )
            return TransferStatus(ref, TransferState.CONFIRMED, row.tx_hash, None, fee)
        if row.status in (StellarTxStatus.FAILED, StellarTxStatus.DEAD):
            return TransferStatus(ref, TransferState.FAILED, row.tx_hash, row.error)
        return TransferStatus(ref, TransferState.PENDING, row.tx_hash)


class StellarAddresses(AddressService):
    """Ready = the account exists, trusts the token (authorized), and isn't at its limit."""

    def __init__(self, config: ChainConfig, horizon: HorizonClient) -> None:
        super().__init__(Chain.STELLAR)
        self.config = config
        self.horizon = horizon

    async def check_can_receive(self, db: AsyncSession, address: str, token: TokenRef) -> Readiness:
        """READY, or NOT_READY with what the owner must do."""
        del db
        address = self.validate(address)
        account = await self.horizon.account(address)
        if account is None:
            return not_ready(
                "The Stellar account doesn't exist yet: send it at least 1.5 XLM to open it."
            )
        if token.native:
            return ready("Account exists.")
        symbol = token.symbol.value
        line = next((b for b in account.get("balances", []) if _is_asset(b, token)), None)
        if line is None:
            return not_ready(f"Add a {symbol} trustline (issuer {token.address}) to the account.")
        if line.get("is_authorized") is False:
            return not_ready(f"The {symbol} issuer hasn't authorized this account's trustline.")
        if Decimal(line.get("balance", "0")) >= Decimal(line.get("limit", "0")):
            return not_ready(f"The account's {symbol} trustline is at its limit; raise the limit.")
        return ready(f"Account exists with a {symbol} trustline.")


def build_gateway(
    config: ChainConfig, keys: KeyManager, horizon: HorizonClient | None = None
) -> PaymentGateway:
    """Stellar's gateway on Horizon (one shared escrow account with muxed ids, D-13)."""
    client = horizon or horizon_for(config)
    wallets = StellarWallets(config, keys, client)
    return PaymentGateway(
        config=config,
        wallets=wallets,
        transfers=StellarTransfers(config, keys, client),
        addresses=StellarAddresses(config, client),
        escrow=strategy_for(config.escrow_kind, config.chain, wallets),
    )


__all__ = [
    "DEAD_CODES",
    "StellarAddresses",
    "StellarError",
    "StellarSigner",
    "StellarTransfers",
    "StellarWallets",
    "asset_of",
    "build_gateway",
    "horizon_for",
]
