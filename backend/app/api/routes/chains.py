"""The chains users can pay on in this deployment (D-03, D-61), and runtime info (FE-12).

- `GET /api/chains`: enabled chains with tokens, provider, display and wallet data.
- `GET /api/meta`: the network mode (the UI shows the demo tools in LOCAL and DEMO),
  the backend version, and the social sign-ins with credentials (the UI hides the rest).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.api.routing import CommittingRoute
from app.auth.providers import github, google
from app.core.config import settings
from app.payments.core.enums import Chain
from app.payments.core.tokens import TokenRef
from app.payments.registry import chain_config, enabled_chains

router = APIRouter(route_class=CommittingRoute, tags=["chains"])

SignInProvider = Literal["google", "github"]


class APIModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class TokenRead(APIModel):
    symbol: str
    decimals: int
    address: str | None
    native: bool


class ChainRead(APIModel):
    chain: str
    display_name: str = Field(alias="displayName")
    network: str
    provider: str
    simulated: bool
    logo_key: str = Field(alias="logoKey")
    payment_tokens: list[TokenRead] = Field(alias="paymentTokens")
    native_token: TokenRead = Field(alias="nativeToken")
    escrow_kind: str = Field(alias="escrowKind")
    explorer_tx_url: str = Field(alias="explorerTxUrl")
    evm_chain_id: int | None = Field(default=None, alias="evmChainId")
    rpc_url: str | None = Field(default=None, alias="rpcUrl")


class MetaRead(APIModel):
    network_mode: str = Field(alias="networkMode")
    version: str
    sign_in_providers: list[SignInProvider] = Field(alias="signInProviders")


def _token(token: TokenRef) -> TokenRead:
    return TokenRead(
        symbol=token.symbol.value,
        decimals=token.decimals,
        address=token.address,
        native=token.native,
    )


def _public_rpc(chain: Chain) -> str | None:
    """The public endpoint a browser wallet uses for this chain (never a keyed one)."""
    return {
        Chain.ARC: settings.ARC_PUBLIC_RPC_URL,
        Chain.SOLANA: settings.SOLANA_PUBLIC_RPC_URL,
        Chain.STELLAR: settings.STELLAR_PUBLIC_HORIZON_URL,
    }.get(chain) or None


@router.get("/chains", response_model=list[ChainRead])
async def list_chains() -> list[ChainRead]:
    """Enabled chains with their tokens and display data."""
    out = []
    for chain in enabled_chains():
        config = chain_config(chain)
        out.append(
            ChainRead(
                chain=chain.value,
                displayName=config.display_name,
                network=config.network_id,
                provider=config.provider.value,
                simulated=config.provider.value == "SIMULATED",
                logoKey=chain.value.lower(),
                paymentTokens=[_token(t) for t in config.payment_tokens],
                nativeToken=_token(config.native_token),
                escrowKind=config.escrow_kind.value,
                explorerTxUrl=config.explorer_tx_url,
                evmChainId=config.evm_chain_id,
                rpcUrl=_public_rpc(chain),
            )
        )
    return out


def _version() -> str:
    try:
        return version("agentic-bay-backend")
    except PackageNotFoundError:
        return "0.0.0"


def _sign_in_providers() -> list[SignInProvider]:
    """The social sign-ins whose client id and secret are both set."""
    out: list[SignInProvider] = []
    if google.configured():
        out.append("google")
    if github.configured():
        out.append("github")
    return out


@router.get("/meta", response_model=MetaRead)
async def get_meta() -> MetaRead:
    """The deployment's network mode, version and configured social sign-ins."""
    return MetaRead(
        networkMode=settings.NETWORK_MODE.value,
        version=_version(),
        signInProviders=_sign_in_providers(),
    )
