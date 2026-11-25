"""Which key manager this deployment uses (KEY_MANAGER, default LOCAL)."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import settings
from app.payments.keys.base import KeyManager
from app.payments.keys.local import LocalKeyManager


@lru_cache(maxsize=1)
def get_key_manager() -> KeyManager:
    """The configured key manager."""
    kind = settings.KEY_MANAGER.strip().upper()
    if kind == "LOCAL":
        return LocalKeyManager()
    raise RuntimeError(f"KEY_MANAGER={kind} is not available yet (only LOCAL)")
