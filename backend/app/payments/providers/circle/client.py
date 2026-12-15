"""A thin async wrapper over the Circle developer-controlled wallets SDK.

The SDK is synchronous; every call runs in a thread. Amounts are decimal strings,
never floats (D-07). The API client is built on first use, so importing this needs
no credentials.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from circle.web3.configurations.api.developer_account_api import DeveloperAccountApi
from circle.web3.configurations.api_client import ApiClient as CfgApiClient
from circle.web3.configurations.configuration import Configuration as CfgConfiguration
from circle.web3.developer_controlled_wallets.api.token_lookup_api import TokenLookupApi
from circle.web3.developer_controlled_wallets.api.transactions_api import TransactionsApi
from circle.web3.developer_controlled_wallets.api.wallet_sets_api import WalletSetsApi
from circle.web3.developer_controlled_wallets.api.wallets_api import WalletsApi
from circle.web3.developer_controlled_wallets.api_client import ApiClient
from circle.web3.developer_controlled_wallets.configuration import Configuration
from circle.web3.developer_controlled_wallets.models import (  # type: ignore[attr-defined]
    CreateTransferTransactionForDeveloperRequest,
    CreateWalletRequest,
    CreateWalletSetRequest,
    FeeLevel,
    TransactionType,
    WalletMetadata,
)

from app.core.config import settings

logger = logging.getLogger(__name__)

_TOKENS: dict[str, dict[str, Any]] = {}

# Circle wants a UUID idempotency key; ours are strings, mapped deterministically.
_IDEMPOTENCY_NAMESPACE = uuid.UUID("6f9d2f4e-0d0f-4c43-9d5e-3e1a7b0c2a11")


def circle_idempotency_key(key: str) -> str:
    """A stable UUID for our idempotency key."""
    return str(uuid.uuid5(_IDEMPOTENCY_NAMESPACE, key))


@dataclass(frozen=True)
class CircleWallet:
    """A Circle wallet: its id, address and blockchain."""

    id: str
    address: str
    blockchain: str


@dataclass(frozen=True)
class CircleBalance:
    """One token balance as Circle reports it."""

    symbol: str
    token_address: str | None
    amount: str  # decimal string


@dataclass(frozen=True)
class CircleTransaction:
    """A Circle transaction's id, state and hash."""

    id: str
    state: str
    tx_hash: str | None


def _unwrap(model: Any) -> Any:
    """The concrete model inside an SDK oneOf wrapper (wallets and wallet sets are
    developer- or end-user-controlled), or the model itself when it isn't wrapped."""
    return getattr(model, "actual_instance", None) or model


def _fetch_public_key() -> str:
    """Circle's RSA public key (for the entity secret), when not configured."""
    if not settings.CIRCLE_API_KEY:
        return ""
    cfg = CfgConfiguration(  # type: ignore[no-untyped-call]
        host=settings.CIRCLE_BASE_URL, access_token=settings.CIRCLE_API_KEY
    )
    result = DeveloperAccountApi(CfgApiClient(configuration=cfg)).get_public_key()  # type: ignore[no-untyped-call]
    return str(result.data.public_key or "")


class CircleClient:
    """Wallets, balances and transfers through Circle."""

    def __init__(self, api_client: Any | None = None) -> None:
        self._api_client = api_client

    def _client(self) -> Any:
        if self._api_client is None:
            config = Configuration(  # type: ignore[no-untyped-call]
                host=settings.CIRCLE_BASE_URL,
                access_token=settings.CIRCLE_API_KEY or None,
                entity_secret=settings.CIRCLE_ENTITY_SECRET or None,
                public_key=settings.CIRCLE_PUBLIC_KEY or _fetch_public_key() or None,
            )
            self._api_client = ApiClient(configuration=config)  # type: ignore[no-untyped-call]
        return self._api_client

    async def create_wallet(
        self, *, name: str, blockchain: str, wallet_set_id: str
    ) -> CircleWallet:
        """One developer-controlled wallet in the deployment's wallet set (D-61)."""
        request = CreateWalletRequest(  # type: ignore[no-untyped-call]
            blockchains=[blockchain],
            count=1,
            wallet_set_id=wallet_set_id,
            metadata=[WalletMetadata(name=name)],  # type: ignore[no-untyped-call]
        )
        result = await asyncio.to_thread(WalletsApi(self._client()).create_wallet, request)  # type: ignore[no-untyped-call]
        wallet = _unwrap(result.data.wallets[0])
        return CircleWallet(str(wallet.id), str(wallet.address or ""), blockchain)

    async def balances(self, wallet_id: str) -> list[CircleBalance]:
        """Token balances of a wallet (amounts as Circle returns them: decimal strings)."""
        result = await asyncio.to_thread(
            WalletsApi(self._client()).list_wallet_balance,  # type: ignore[no-untyped-call]
            wallet_id,
        )
        out = []
        for entry in result.data.token_balances or []:
            token = entry.token
            out.append(
                CircleBalance(
                    symbol=str(getattr(token, "symbol", "") or "").upper(),
                    token_address=getattr(token, "token_address", None),
                    amount=str(entry.amount),
                )
            )
        return out

    async def transfer(
        self,
        *,
        wallet_id: str,
        destination: str,
        amount: str,
        blockchain: str,
        token_address: str | None,
        idempotency_key: str,
    ) -> CircleTransaction:
        """Send `amount` (decimal string) of the token to `destination`."""
        request = CreateTransferTransactionForDeveloperRequest(  # type: ignore[no-untyped-call]
            wallet_id=wallet_id,
            destination_address=destination,
            amounts=[amount],
            fee_level=FeeLevel.MEDIUM,
            idempotency_key=circle_idempotency_key(idempotency_key),
            blockchain=blockchain,
            token_address=token_address or "",
        )
        result = await asyncio.to_thread(
            TransactionsApi(self._client()).create_developer_transaction_transfer,  # type: ignore[no-untyped-call]
            request,
        )
        tx = result.data.transaction
        return CircleTransaction(
            str(tx.id), str(tx.state.value if tx.state else "INITIATED"), tx.tx_hash or None
        )

    async def transaction(self, transaction_id: str) -> CircleTransaction:
        """A transaction's current state."""
        result = await asyncio.to_thread(
            TransactionsApi(self._client()).get_transaction,  # type: ignore[no-untyped-call]
            transaction_id,
        )
        tx = result.data.transaction
        return CircleTransaction(
            str(tx.id), str(tx.state.value if tx.state else "INITIATED"), tx.tx_hash or None
        )

    async def list_inbound(
        self, *, wallet_ids: list[str], since: datetime | None, page_after: str | None = None
    ) -> list[dict[str, Any]]:
        """One page (up to 50) of inbound transactions into these wallets, oldest first,
        as camelCase dicts (the shape webhooks carry)."""
        result = await asyncio.to_thread(
            TransactionsApi(self._client()).list_transactions,  # type: ignore[no-untyped-call]
            wallet_ids=",".join(wallet_ids),
            tx_type=TransactionType.INBOUND,
            var_from=since,
            page_after=uuid.UUID(page_after) if page_after else None,
            page_size=50,
            order="ASC",
        )
        return [tx.to_dict() for tx in result.data.transactions or []]

    async def token(self, token_id: str) -> dict[str, Any]:
        """A token's symbol, decimals and contract or mint address (cached: they never
        change)."""
        cached = _TOKENS.get(token_id)
        if cached is not None:
            return cached
        result = await asyncio.to_thread(
            TokenLookupApi(self._client()).get_token_id,  # type: ignore[no-untyped-call]
            uuid.UUID(token_id),
        )
        token: dict[str, Any] = result.data.token.to_dict()
        _TOKENS[token_id] = token
        return token

    async def notification_public_key(self, key_id: str) -> str:
        """The base64 DER (SPKI) ECDSA key that signs webhooks with this key id.

        GET /v2/notifications/publicKey/{id}, with our API key (static per id).
        """
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{settings.CIRCLE_BASE_URL.rstrip('/')}/v2/notifications/publicKey/{key_id}",
                headers={"Authorization": f"Bearer {settings.CIRCLE_API_KEY}"},
            )
        response.raise_for_status()
        return str(response.json()["data"]["publicKey"])

    async def create_wallet_set(self, name: str) -> str:
        """A new wallet set; returns its id (one per deployment, CIRCLE_WALLET_SET_ID)."""
        request = CreateWalletSetRequest(name=name)  # type: ignore[no-untyped-call]
        result = await asyncio.to_thread(
            WalletSetsApi(self._client()).create_wallet_set,  # type: ignore[no-untyped-call]
            request,
        )
        return str(_unwrap(result.data.wallet_set).id)
