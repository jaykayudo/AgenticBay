"""Phase 13 acceptance on real Postgres: the marketplace filters (FE-02, D-92).

Several categories (any-of), a price range over FIXED prices (quoted agents only
without a price filter), the rating floor, a payable chain, and funded-only; the
same filters on the list route, with `payableChains` and `priceRange` on each card.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.main import app
from app.models.agents import Agent, AgentAction, AgentStatus, AgentTier
from app.models.payments import AgentPayoutAddress
from app.models.users import User, UserRole, UserStatus
from app.payments.core.enums import Chain, ReadinessStatus
from app.services.search_service import MarketplaceFilters, SearchService, parse_categories

ADDRESSES = {
    Chain.ARC: "0x52908400098527886E0F7030069857D2E4169EE7",
    Chain.SOLANA: "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
}


async def add_agent(
    db: AsyncSession,
    owner: User,
    name: str,
    *,
    categories: list[str],
    prices: list[str | None],
    rating: str = "4.0",
    chains: tuple[Chain, ...] = (Chain.ARC,),
    tier: AgentTier = AgentTier.LEVEL_1,
    funded: bool = False,
) -> Agent:
    agent = Agent(
        owner_id=owner.id,
        name=name,
        slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}",
        description=f"{name} does things",
        base_url=f"https://{uuid.uuid4().hex[:8]}.example.com",
        status=AgentStatus.ACTIVE,
        categories=categories,
        tags=[],
        pricing_summary={},
        avg_rating=Decimal(rating),
        tier=tier,
    )
    agent.orchestrator_api_key = f"key-{uuid.uuid4().hex}"
    db.add(agent)
    await db.flush()
    for i, price in enumerate(prices):
        pricing: dict[str, Any] = (
            {"model": "FIXED", "amount": price, "token": "USDC"}
            if price is not None
            else {"model": "QUOTED", "token": "USDC"}
        )
        db.add(
            AgentAction(
                agent_id=agent.id,
                name=f"act{i}",
                description="d",
                input_schema={},
                price=Decimal(price) if price is not None else None,
                pricing=pricing,
                funding=(
                    {"required": True, "max_principal": "100", "purpose": "ads"}
                    if funded and i == 0
                    else None
                ),
            )
        )
    for chain in chains:
        db.add(
            AgentPayoutAddress(
                agent_id=agent.id,
                chain=chain,
                token="USDC",
                address=ADDRESSES[chain],
                readiness_status=ReadinessStatus.READY,
            )
        )
    await db.flush()
    return agent


@pytest.fixture
async def world(db: AsyncSession) -> dict[str, Agent]:
    owner = User(
        email=f"{uuid.uuid4().hex[:8]}@example.com", role=UserRole.BUYER, status=UserStatus.ACTIVE
    )
    db.add(owner)
    await db.flush()
    return {
        "writer": await add_agent(
            db, owner, "Writer", categories=["writing"], prices=["5"], rating="4.8"
        ),
        "coder": await add_agent(
            db,
            owner,
            "Coder",
            categories=["code", "data"],
            prices=["40", "80"],
            rating="3.5",
            chains=(Chain.ARC, Chain.SOLANA),
        ),
        "quoter": await add_agent(db, owner, "Quoter", categories=["data"], prices=[None]),
        "funder": await add_agent(
            db,
            owner,
            "Funder",
            categories=["marketing"],
            prices=["20"],
            tier=AgentTier.LEVEL_2,
            funded=True,
            chains=(Chain.SOLANA,),
        ),
        # Declares funding but LEVEL_1 can't take principal: not "funded"
        "pretender": await add_agent(
            db, owner, "Pretender", categories=["marketing"], prices=["20"], funded=True
        ),
    }


async def names(db: AsyncSession, world: dict[str, Agent], filters: MarketplaceFilters) -> set[str]:
    result = await SearchService(db).list_agents(
        filters=filters, sort="relevance", page=1, page_size=100, q=None
    )
    ours = {agent.id for agent in world.values()}
    return {agent.name for agent in result.agents if agent.id in ours}


async def test_categories_are_any_of(db: AsyncSession, world: dict[str, Agent]) -> None:
    filters = MarketplaceFilters(categories=parse_categories(["writing,code"]))
    assert await names(db, world, filters) == {"Writer", "Coder"}
    filters = MarketplaceFilters(categories=parse_categories(["data"]))
    assert await names(db, world, filters) == {"Coder", "Quoter"}


async def test_price_range_uses_fixed_prices_and_drops_quoted(
    db: AsyncSession, world: dict[str, Agent]
) -> None:
    assert "Quoter" in await names(db, world, MarketplaceFilters())
    in_range = MarketplaceFilters(min_price=Decimal("10"), max_price=Decimal("50"))
    assert await names(db, world, in_range) == {"Coder", "Funder", "Pretender"}
    assert await names(db, world, MarketplaceFilters(max_price=Decimal("5"))) == {"Writer"}
    assert await names(db, world, MarketplaceFilters(min_price=Decimal("60"))) == {"Coder"}


async def test_rating_chain_and_funded(db: AsyncSession, world: dict[str, Agent]) -> None:
    assert await names(db, world, MarketplaceFilters(min_rating=Decimal("4.5"))) == {"Writer"}
    assert await names(db, world, MarketplaceFilters(chain="SOLANA")) == {"Coder", "Funder"}
    assert await names(db, world, MarketplaceFilters(funded=True)) == {"Funder"}
    combined = MarketplaceFilters(categories=("code", "marketing"), chain="SOLANA", funded=True)
    assert await names(db, world, combined) == {"Funder"}


async def test_search_hits_use_the_same_filters(db: AsyncSession, world: dict[str, Agent]) -> None:
    service = SearchService(db)  # search loads agents with their actions, like this
    coder, pretender, quoter = [
        await service.get_agent_detail(world[name].id) for name in ("coder", "pretender", "quoter")
    ]
    assert coder and pretender and quoter
    assert MarketplaceFilters(chain="SOLANA", min_price=Decimal("70")).matches(
        coder, ["ARC", "SOLANA"]
    )
    assert not MarketplaceFilters(chain="SOLANA").matches(coder, ["ARC"])
    assert not MarketplaceFilters(funded=True).matches(pretender, ["ARC"])
    assert not MarketplaceFilters(min_price=Decimal("1")).matches(quoter, ["ARC"])


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async def get_test_session():  # type: ignore[no-untyped-def]
        yield db

    app.dependency_overrides[get_session] = get_test_session
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http
    app.dependency_overrides.clear()


async def test_list_route_filters_and_card_fields(
    client: httpx.AsyncClient, world: dict[str, Agent]
) -> None:
    response = await client.get(
        "/api/marketplace/agents",
        params=[("categories", "code"), ("categories", "marketing"), ("chain", "solana")],
    )
    assert response.status_code == 200
    ours = {str(a.id) for a in world.values()}
    items = {i["name"]: i for i in response.json()["items"] if i["id"] in ours}
    assert set(items) == {"Coder", "Funder"}
    assert items["Coder"]["payableChains"] == ["ARC", "SOLANA"]
    assert items["Coder"]["priceRange"] == {
        "min": "40",
        "max": "80",
        "token": "USDC",
        "quoted": False,
    }
    assert items["Funder"]["funded"] is True and items["Funder"]["tier"] == "LEVEL_2"

    bad = await client.get("/api/marketplace/agents", params={"min_price": 9, "max_price": 1})
    assert bad.status_code == 422
    detail = await client.get(f"/api/marketplace/agents/{world['coder'].id}")
    body = detail.json()
    assert body["payableChains"] == ["ARC", "SOLANA"]
    assert body["viewerIsOwner"] is False and body["reviewCount"] == 0
    reviews = await client.get(f"/api/marketplace/agents/{world['coder'].id}/reviews")
    assert reviews.json()["items"] == []
