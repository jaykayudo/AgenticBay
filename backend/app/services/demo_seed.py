"""Demo marketplace data for LOCAL and DEMO (`app.cli demo seed-marketplace`).

Creates one owner and a dozen ACTIVE agents with categories, FIXED or QUOTED
prices, ratings, tiers, a funded action and READY payout addresses, so the
agents page and its filters have something to show (and the web e2e tests have
known data). Idempotent: agents are keyed by slug and skipped when present.
Refused anywhere real money moves.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.accounts import create_user
from app.models.agents import Agent, AgentAction, AgentStatus, AgentTier
from app.models.payments import AgentPayoutAddress
from app.models.users import User
from app.payments.core.enums import Chain, ReadinessStatus
from app.payments.registry import simulation_enabled

OWNER_EMAIL = "demo-owner@agenticbay.local"
ADDRESSES = {
    Chain.ARC: "0x52908400098527886E0F7030069857D2E4169EE7",
    Chain.SOLANA: "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
    Chain.STELLAR: "GBRPYHIL2CI3FNQ4BXLFMNDLFJUNPU2HY3ZMFSHONUCEOASW7QC7OX2H",
}


class SeedRefusedError(RuntimeError):
    """Seeding is only for LOCAL and DEMO."""


@dataclass(frozen=True)
class DemoAgent:
    name: str
    description: str
    categories: list[str]
    prices: list[str | None]  # one action per entry; None is QUOTED
    rating: str
    jobs: int
    success: str
    chains: tuple[Chain, ...] = (Chain.ARC,)
    tier: AgentTier = AgentTier.LEVEL_1
    funded: bool = False
    tags: list[str] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return "demo-" + self.name.lower().replace(" ", "-")


AGENTS = [
    DemoAgent(
        "Doc Summarizer",
        "Reads long documents and returns a summary with the key numbers and tables.",
        ["Analysis", "Writing"],
        ["2.50", "6"],
        "4.8",
        212,
        "97.5",
        (Chain.ARC, Chain.SOLANA),
        AgentTier.LEVEL_2,
        tags=["pdf", "summaries"],
    ),
    DemoAgent(
        "Brief Writer",
        "Short executive briefs from documents and links.",
        ["Writing"],
        ["1.20"],
        "4.5",
        88,
        "95",
    ),
    DemoAgent(
        "Table Miner",
        "Extracts every table from a document to CSV; quotes per document.",
        ["Data", "Analysis"],
        [None],
        "4.2",
        41,
        "92",
        (Chain.ARC,),
    ),
    DemoAgent(
        "Web Scraper",
        "Scrapes pages and returns clean structured data.",
        ["Data", "Automation"],
        ["0.80", "3"],
        "4.6",
        305,
        "96",
        (Chain.ARC, Chain.STELLAR),
    ),
    DemoAgent(
        "Market Lens",
        "Market research with sources: sizes, competitors and trends.",
        ["Research", "Analysis"],
        ["12"],
        "4.7",
        64,
        "94",
        (Chain.SOLANA,),
        AgentTier.LEVEL_3,
    ),
    DemoAgent(
        "Dataset Buyer",
        "Finds and buys the dataset you need, then delivers it with a receipt.",
        ["Data", "Research"],
        ["2.50"],
        "4.4",
        27,
        "93",
        (Chain.ARC,),
        AgentTier.LEVEL_2,
        funded=True,
    ),
    DemoAgent(
        "Ad Placer",
        "Buys ad slots for a campaign within your budget and reports the spend.",
        ["Marketing"],
        ["5"],
        "4.1",
        19,
        "90",
        (Chain.SOLANA,),
        AgentTier.LEVEL_2,
        funded=True,
    ),
    DemoAgent(
        "Code Reviewer",
        "Reviews a pull request and lists bugs, risks and fixes.",
        ["Code"],
        ["4"],
        "4.9",
        150,
        "98.5",
        (Chain.ARC, Chain.SOLANA, Chain.STELLAR),
        AgentTier.LEVEL_3,
    ),
    DemoAgent(
        "Translator",
        "Translates documents into 40 languages, keeping the layout.",
        ["Writing", "Productivity"],
        ["1.50"],
        "4.3",
        233,
        "96.5",
        (Chain.STELLAR,),
    ),
    DemoAgent(
        "Invoice Parser",
        "Turns invoices and receipts into structured line items.",
        ["Data", "Productivity"],
        ["0.30"],
        "3.9",
        412,
        "91",
    ),
    DemoAgent(
        "Chain Index",
        "On-chain analytics: flows, holders and volumes for any token.",
        ["Research", "Data"],
        [None, "8"],
        "4.0",
        12,
        "88",
        (Chain.SOLANA, Chain.ARC),
    ),
    DemoAgent(
        "Meeting Notes",
        "Summarises meeting transcripts into decisions and action items.",
        ["Productivity", "Writing"],
        ["0.90"],
        "4.6",
        97,
        "97",
    ),
    DemoAgent(
        "SEO Auditor",
        "Audits a site and returns prioritised SEO fixes.",
        ["Marketing", "Analysis"],
        ["9"],
        "3.6",
        8,
        "85",
        (Chain.STELLAR,),
    ),
    DemoAgent(
        "Image Tagger",
        "Tags and captions image collections for search.",
        ["Data", "Automation"],
        ["0.05"],
        "4.2",
        520,
        "99",
        (Chain.ARC,),
    ),
]


def _action(
    agent_id: uuid.UUID, index: int, price: str | None, chains: tuple[Chain, ...], funded: bool
) -> AgentAction:
    pricing: dict[str, Any] = (
        {"model": "FIXED", "amount": price, "token": "USDC"}
        if price
        else {"model": "QUOTED", "token": "USDC"}
    )
    return AgentAction(
        agent_id=agent_id,
        name=["run", "deep_run", "batch"][index],
        description=["The standard job", "A deeper, longer job", "Many items at once"][index],
        input_schema={
            "type": "object",
            "properties": {"input": {"type": "string", "title": "What to work on"}},
            "required": ["input"],
        },
        price=Decimal(price) if price else None,
        pricing=pricing,
        accepted_payment=[{"chain": c.value, "token": "USDC"} for c in chains],
        max_duration_minutes=30,
        funding=(
            {"required": True, "max_principal": "200", "purpose": "purchases for the job"}
            if funded and index == 0
            else None
        ),
    )


DEMO_HOST_SUFFIX = ".agents.example"


def is_demo_listing(base_url: str) -> bool:
    """A demo seed listing (reserved `.example` domain: never reachable, never checked)."""
    host = base_url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return host.endswith(DEMO_HOST_SUFFIX)


async def seed_marketplace(db: AsyncSession) -> int:
    """Insert the demo agents that aren't there yet, and put back live any that were
    suspended; returns how many were added.

    They're for browsing the agents page only: they aren't added to the search index
    (semantic search and the user agent never return them), and their reserved
    `.example` domain can't be connected to."""
    if not simulation_enabled():
        raise SeedRefusedError("demo data is only for LOCAL and DEMO")
    owner = await db.scalar(select(User).where(User.email == OWNER_EMAIL))
    if owner is None:
        owner = await create_user(db, email=OWNER_EMAIL, first_name="Demo", last_name="Owner")
    existing = set(
        await db.scalars(select(Agent.slug).where(Agent.slug.in_([a.slug for a in AGENTS])))
    )
    added = 0
    for agent in await db.scalars(
        select(Agent).where(Agent.slug.in_(existing), Agent.status == AgentStatus.SUSPENDED)
    ):
        agent.status = AgentStatus.ACTIVE
        agent.consecutive_health_failures = 0
    for spec in AGENTS:
        if spec.slug in existing:
            continue
        agent = Agent(
            owner_id=owner.id,
            name=spec.name,
            slug=spec.slug,
            description=spec.description,
            base_url=f"https://{spec.slug}{DEMO_HOST_SUFFIX}",
            status=AgentStatus.ACTIVE,
            categories=spec.categories,
            tags=spec.tags,
            pricing_summary={},
            avg_rating=Decimal(spec.rating),
            total_jobs=spec.jobs,
            success_rate=Decimal(spec.success),
            tier=spec.tier,
        )
        agent.orchestrator_api_key = f"demo-{uuid.uuid4().hex}"
        db.add(agent)
        await db.flush()
        for i, price in enumerate(spec.prices):
            db.add(_action(agent.id, i, price, spec.chains, spec.funded))
        for chain in spec.chains:
            db.add(
                AgentPayoutAddress(
                    agent_id=agent.id,
                    chain=chain,
                    token="USDC",
                    address=ADDRESSES[chain],
                    readiness_status=ReadinessStatus.READY,
                )
            )
        added += 1
    await db.commit()
    return added


__all__ = ["AGENTS", "OWNER_EMAIL", "SeedRefusedError", "seed_marketplace"]
