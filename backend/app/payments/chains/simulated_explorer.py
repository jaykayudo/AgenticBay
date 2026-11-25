"""The explorer link for simulated transactions: an internal admin page."""

from __future__ import annotations

from app.core.config import settings


def simulated_explorer() -> str:
    """Template for a simulated transaction's page."""
    return f"{settings.FRONTEND_URL.rstrip('/')}/admin/simulated/tx/{{tx_hash}}"
