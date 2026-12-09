"""Test doubles shared across test modules."""

from __future__ import annotations

from typing import Any

from app.notifications import delivery
from app.notifications.email import render_email
from app.notifications.email_transports import EmailMessage


class RecordingEmailQueue:
    """Stands in for the notifications queue: renders each queued email and keeps it."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.events: list[str] = []

    def enqueue(self, event: str, to: str, data: dict[str, Any]) -> None:
        self.events.append(event)
        self.messages.append(render_email(event, to, data))

    def install(self) -> RecordingEmailQueue:
        """Route `delivery.enqueue_email` here (conftest restores it after each test)."""
        delivery.enqueue_email = self.enqueue  # type: ignore[assignment]
        return self


class FakeRedis:
    """Enough of redis.asyncio for auth flows: strings, counters, TTLs (time doesn't pass)."""

    async def publish(self, channel: str, message: Any) -> int:
        """Pub/sub isn't simulated: nobody listens."""
        del channel, message
        return 0

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def set(
        self, key: str, value: Any, ex: int | None = None, nx: bool = False
    ) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = str(value)
        self.ttls[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def getdel(self, key: str) -> str | None:
        self.ttls.pop(key, None)
        return self.values.pop(key, None)

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += self.values.pop(key, None) is not None
            self.ttls.pop(key, None)
        return removed

    async def incr(self, key: str) -> int:
        value = int(self.values.get(key, "0")) + 1
        self.values[key] = str(value)
        self.ttls.setdefault(key, None)
        return value

    async def expire(self, key: str, seconds: int) -> bool:
        if key not in self.values:
            return False
        self.ttls[key] = seconds
        return True

    async def ttl(self, key: str) -> int:
        if key not in self.values:
            return -2
        ttl = self.ttls.get(key)
        return -1 if ttl is None else ttl

    async def exists(self, *keys: str) -> int:
        return sum(key in self.values for key in keys)


async def open_payments(db: Any, amount_base: int = 0) -> None:
    """Set a network fee (default 0) on every enabled chain for USDC, and commit: without
    one, invoices are refused and the chain isn't offered to buyers."""
    from app.payments.network_fees import set_network_fee  # noqa: PLC0415
    from app.payments.registry import enabled_chains  # noqa: PLC0415

    for chain in enabled_chains():
        await set_network_fee(
            db, chain=chain, token="USDC", amount_base=amount_base, by=None, reason="tests"
        )
    await db.commit()
