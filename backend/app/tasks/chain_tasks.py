"""Chain-layer timers (Phase 6)."""

from __future__ import annotations

from app.core.database import AsyncSessionLocal
from app.payments.core.escrow import release_cooldowns
from app.payments.registry import simulation_enabled
from app.tasks.tracking import tracked_task


@tracked_task("escrow.cooldown_release")
async def release_escrow_cooldowns() -> dict[str, int]:
    """Pooled escrow addresses past their cooldown become AVAILABLE again."""
    async with AsyncSessionLocal() as db:
        released = await release_cooldowns(db)
        await db.commit()
    return {"released": released}


@tracked_task("sim.confirm_transfers")
async def confirm_simulated_transfers() -> dict[str, int]:
    """Settle matured simulated transfers (LOCAL and DEMO only; reads settle lazily too)."""
    if not simulation_enabled():
        return {"settled": 0}
    from app.payments.providers.simulated.state import confirm_due  # noqa: PLC0415

    async with AsyncSessionLocal() as db:
        settled = await confirm_due(db)
        await db.commit()
    return {"settled": settled}
