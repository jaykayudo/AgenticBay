"""Circle-backed wallets, transfers and address checks."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.payments import CircleCustodyWallet, CustodyWallet
from app.payments.chains.solana.readiness import solana_token_account_readiness
from app.payments.core.addresses import AddressService
from app.payments.core.config import ChainConfig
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
    ready,
)
from app.payments.core.wallets import WalletProvider
from app.payments.providers.circle.client import CircleClient

# Circle's CONFIRMED is "in a block, waiting for confirmations": final only at COMPLETE
_CONFIRMED = {"COMPLETE"}
_FAILED = {"FAILED", "CANCELLED", "DENIED"}


class CircleWallets(WalletProvider):
    """Developer-controlled wallets in the deployment's wallet set."""

    def __init__(self, config: ChainConfig, client: CircleClient) -> None:
        self.config = config
        self.client = client

    async def create_wallet(
        self, db: AsyncSession, *, label: str, open_accounts: bool = True
    ) -> CustodyWalletRef:
        """A Circle wallet on this chain, recorded in the custody layer."""
        wallet = await self.client.create_wallet(
            name=label,
            blockchain=self.config.network_id,
            wallet_set_id=settings.CIRCLE_WALLET_SET_ID,
        )
        custody = CustodyWallet(
            chain=self.config.chain,
            provider=ProviderKind.CIRCLE,
            address=wallet.address,
            label=label,
        )
        db.add(custody)
        await db.flush()
        db.add(
            CircleCustodyWallet(
                custody_wallet_id=custody.id,
                circle_wallet_id=wallet.id,
                circle_wallet_set_id=settings.CIRCLE_WALLET_SET_ID,
            )
        )
        await db.flush()
        return CustodyWalletRef(custody.id, self.config.chain, ProviderKind.CIRCLE, wallet.address)

    async def _circle_id(self, db: AsyncSession, custody_wallet_id: object) -> str:
        row = await db.get(CircleCustodyWallet, custody_wallet_id)
        if row is None:
            raise LookupError("not a Circle custody wallet")
        return row.circle_wallet_id

    async def get_balances(self, db: AsyncSession, address: str) -> list[Money]:
        """Balances of known tokens, parsed from Circle's decimal strings."""
        custody = await db.scalar(
            select(CustodyWallet).where(
                CustodyWallet.chain == self.config.chain, CustodyWallet.address == address
            )
        )
        if custody is None:
            return []
        found: dict[TokenRef, Money] = {}
        for balance in await self.client.balances(await self._circle_id(db, custody.id)):
            token = self._token_for(balance.symbol, balance.token_address)
            if token is None:
                continue
            # Arc: native USDC is the same balance as the ERC-20, kept in its 6-decimal
            # units; when Circle reports both, the ERC-20 entry wins (no double count)
            money = self.config.in_balance_units(
                parse_amount(balance.amount, token), round_up=False
            )
            if money.token in found and token.native:
                continue
            found[money.token] = money
        return list(found.values())

    def _token_for(self, symbol: str, token_address: str | None) -> TokenRef | None:
        """Match by contract or mint address; a balance without one is the native token.

        Symbols alone are ambiguous on Arc, where the native gas token is also USDC.
        """
        if not token_address:
            native = self.config.native_token
            return native if native.symbol.value == symbol else None
        wanted = token_address.lower()
        for token in self.config.payment_tokens:
            if token.address and token.address.lower() == wanted:
                return token
        return None


class CircleTransfers(TransferService):
    """Transfers through Circle; Circle dedupes on our (mapped) idempotency key."""

    def __init__(self, config: ChainConfig, client: CircleClient) -> None:
        self.config = config
        self.client = client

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
        """Submit the transfer (amount as a decimal string).

        Circle sponsors gas through its Gas Station, so `fee_payer` isn't passed on.
        """
        del fee_payer
        row = await db.get(CircleCustodyWallet, from_wallet.id)
        if row is None:
            raise LookupError("not a Circle custody wallet")
        tx = await self.client.transfer(
            wallet_id=row.circle_wallet_id,
            destination=to_address,
            amount=format_amount(money),
            blockchain=self.config.network_id,
            token_address=money.token.address,
            idempotency_key=idempotency_key,
        )
        return TransferRef(self.config.chain, tx.id, tx.tx_hash)

    async def get(self, db: AsyncSession, ref: TransferRef) -> TransferStatus:
        """Circle's state mapped to ours."""
        tx = await self.client.transaction(ref.id)
        state = (
            TransferState.CONFIRMED
            if tx.state in _CONFIRMED
            else TransferState.FAILED
            if tx.state in _FAILED
            else TransferState.PENDING
        )
        return TransferStatus(
            ref, state, tx.tx_hash, tx.state if state == TransferState.FAILED else None
        )


class CircleAddresses(AddressService):
    """Arc: a valid checksummed address. Solana: its token account exists (RPC)."""

    def __init__(self, config: ChainConfig) -> None:
        super().__init__(config.chain)
        self.config = config

    async def check_can_receive(self, db: AsyncSession, address: str, token: TokenRef) -> Readiness:
        """Readiness by chain rules."""
        address = self.validate(address)
        if self.chain == Chain.SOLANA:
            return await solana_token_account_readiness(
                self.config.endpoints.rpc_url, address, token
            )
        return ready("Valid Arc address.")


def build_gateway(config: ChainConfig, client: CircleClient | None = None) -> PaymentGateway:
    """The chain's gateway on Circle."""
    circle = client or CircleClient()
    wallets = CircleWallets(config, circle)
    return PaymentGateway(
        config=config,
        wallets=wallets,
        transfers=CircleTransfers(config, circle),
        addresses=CircleAddresses(config),
        escrow=strategy_for(config.escrow_kind, config.chain, wallets),
    )
