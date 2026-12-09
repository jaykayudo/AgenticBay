"""The simulated provider's wallets, transfers and address checks."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payments import (
    CustodyWallet,
    KeyAlgorithm,
    SimBalance,
    SimTransfer,
    SimulatedCustodyWallet,
)
from app.payments.core.addresses import AddressService
from app.payments.core.config import ChainConfig
from app.payments.core.encoding import evm_address, solana_address, stellar_address
from app.payments.core.enums import Chain, ProviderKind, TokenSymbol, TransferState
from app.payments.core.money import Money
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
from app.payments.providers.simulated import state

_ALGORITHM = {
    Chain.ARC: KeyAlgorithm.SECP256K1,
    Chain.SOLANA: KeyAlgorithm.ED25519,
    Chain.STELLAR: KeyAlgorithm.ED25519,
}


def address_for(chain: Chain, public_key: bytes) -> str:
    """The chain-format address of a public key."""
    if chain == Chain.ARC:
        return evm_address(public_key)
    if chain == Chain.SOLANA:
        return solana_address(public_key)
    return stellar_address(public_key)


class SimulatedWallets(WalletProvider):
    """Custody wallets backed by managed keys; their token accounts open at creation."""

    def __init__(self, config: ChainConfig, keys: KeyManager) -> None:
        self.config = config
        self.keys = keys

    async def create_wallet(
        self, db: AsyncSession, *, label: str, open_accounts: bool = True
    ) -> CustodyWalletRef:
        """A new keypair, its custody rows, and (unless the owner activates it) open
        token accounts (trustline, ATA)."""
        key = await self.keys.create_key(
            db, f"sim:{self.config.chain}:{label}", _ALGORITHM[self.config.chain]
        )
        address = address_for(self.config.chain, key.public_key)
        wallet = CustodyWallet(
            chain=self.config.chain, provider=ProviderKind.SIMULATED, address=address, label=label
        )
        db.add(wallet)
        await db.flush()
        db.add(SimulatedCustodyWallet(custody_wallet_id=wallet.id, key_ref=key.id))
        if open_accounts:
            for symbol in self.config.tokens_by_symbol:
                await state.balance_row(db, self.config.chain, address, symbol, create=True)
        await db.flush()
        return CustodyWalletRef(wallet.id, self.config.chain, ProviderKind.SIMULATED, address)

    async def get_balances(self, db: AsyncSession, address: str) -> list[Money]:
        """Confirmed balances (matured transfers are settled first)."""
        await state.confirm_due(db)
        tokens = self.config.tokens_by_symbol
        rows = await db.scalars(
            select(SimBalance).where(
                SimBalance.chain == self.config.chain, SimBalance.address == address
            )
        )
        return [
            Money(int(row.balance_base), tokens[row.token]) for row in rows if row.token in tokens
        ]


class SimulatedTransfers(TransferService):
    """Transfers signed with the custody wallet's managed key; they confirm after a delay."""

    def __init__(self, config: ChainConfig, keys: KeyManager) -> None:
        self.config = config
        self.keys = keys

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
        """Sign and record the transfer; the same key returns the first one. The gas
        comes from `fee_payer` when given (the GAS wallet fronting escrow sends)."""
        existing = await db.scalar(
            select(SimTransfer).where(SimTransfer.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return TransferRef(self.config.chain, str(existing.id), existing.tx_hash)
        custody = await db.get(SimulatedCustodyWallet, from_wallet.id)
        if custody is None:
            raise state.SimulatedChainError(f"{from_wallet.address} is not a simulated wallet")
        payload = json.dumps(
            {
                "chain": self.config.chain.value,
                "from": from_wallet.address,
                "to": to_address,
                "to_ref": to_ref,
                "token": money.token.symbol.value,
                "amount": str(money.amount_base),
                "key": idempotency_key,
            },
            sort_keys=True,
        ).encode()
        signature = await self.keys.sign(db, custody.key_ref, payload)
        transfer = await state.record_transfer(
            db,
            chain=self.config.chain,
            from_address=from_wallet.address,
            to_address=to_address,
            to_ref=to_ref,
            token=money.token.symbol.value,
            amount=money.amount_base,
            external=False,
            idempotency_key=idempotency_key,
            signature=signature.hex(),
            fee=self._gas(),
            fee_payer_address=fee_payer.address if fee_payer else None,
        )
        return TransferRef(self.config.chain, str(transfer.id), transfer.tx_hash)

    def _gas(self) -> tuple[str, int]:
        return self.config.native_token.symbol.value, state.SIM_GAS[self.config.chain]

    async def open_trustline(
        self, db: AsyncSession, wallet: CustodyWalletRef, token: TokenRef, idempotency_key: str
    ) -> TransferRef:
        """Stellar `changeTrust`: opens the token's balance row, paid from the XLM."""
        if self.config.chain != Chain.STELLAR:
            raise NotImplementedError(f"{self.config.chain} has no trustlines")
        existing = await db.scalar(
            select(SimTransfer).where(SimTransfer.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return TransferRef(self.config.chain, str(existing.id), existing.tx_hash)
        native = await state.balance_row(db, self.config.chain, wallet.address, "XLM")
        if native is None or int(native.balance_base) <= 0:
            raise state.SimulatedChainError("the Stellar account doesn't exist yet (no XLM)")
        await state.balance_row(
            db, self.config.chain, wallet.address, token.symbol.value, create=True
        )
        transfer = await state.record_transfer(
            db,
            chain=self.config.chain,
            from_address=wallet.address,
            to_address=wallet.address,
            to_ref="",
            token=token.symbol.value,
            amount=0,
            external=False,
            idempotency_key=idempotency_key,
            scenario="changeTrust",
            fee=self._gas(),
        )
        return TransferRef(self.config.chain, str(transfer.id), transfer.tx_hash)

    async def get(self, db: AsyncSession, ref: TransferRef) -> TransferStatus:
        """The transfer's state (matured transfers are settled first)."""
        await state.confirm_due(db)
        transfer = await db.get(SimTransfer, uuid.UUID(ref.id), populate_existing=True)
        if transfer is None:
            raise state.SimulatedChainError(f"no simulated transfer {ref.id}")
        fee = None
        if transfer.fee_base is not None and transfer.status == TransferState.CONFIRMED:
            # The simulator deducts gas from the balance row of `fee_token`, so the fee is
            # in that balance's units (Arc: the 6-decimal USDC, not 18-decimal native)
            fee = Money(
                int(transfer.fee_base),
                self.config.token(transfer.fee_token or self.config.native_token.symbol),
            )
        return TransferStatus(ref, transfer.status, transfer.tx_hash, transfer.failure_reason, fee)


class SimulatedAddresses(AddressService):
    """Readiness as on the real chain, from the simulated state.

    Arc: any valid checksummed address. Solana: the USDC token account exists.
    Stellar: the account exists (holds XLM) and has a USDC trustline.
    """

    async def check_can_receive(self, db: AsyncSession, address: str, token: TokenRef) -> Readiness:
        """READY or NOT_READY with what to do (the dev routes do it in DEMO)."""
        address = self.validate(address)
        if self.chain == Chain.ARC:
            return ready("Valid Arc address.")
        symbol = token.symbol.value
        if self.chain == Chain.SOLANA:
            if await state.balance_row(db, self.chain, address, symbol) is None:
                return not_ready(
                    f"The address has no {symbol} token account yet. Receive any {symbol} once "
                    "to open it (in DEMO: Simulate → Fund)."
                )
            return ready(f"{symbol} token account exists.")
        native = await state.balance_row(db, self.chain, address, TokenSymbol.XLM.value)
        if native is None or int(native.balance_base) <= 0:
            return not_ready(
                "The Stellar account doesn't exist yet: fund it with XLM (in DEMO: Simulate → Fund)."
            )
        if await state.balance_row(db, self.chain, address, symbol) is None:
            return not_ready(
                f"Add a {symbol} trustline to the account (in DEMO: Simulate → Trustline)."
            )
        return ready(f"Account exists with a {symbol} trustline.")
