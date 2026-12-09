"""Run Flower (Celery monitoring) for `backend/start`: `uv run python -m app.flower`.

Needs FLOWER_BASIC_AUTH ("user:password"); without it this exits at once, so a
deployment that doesn't want Flower just leaves it unset. It serves under
/admin/flower on FLOWER_PORT, the same prefix as behind the nginx proxy (D-55), so
FLOWER_URL is http://localhost:5555/admin/flower/ locally.
"""

from __future__ import annotations

import os
import sys

from app.core.config import settings


def main() -> int:
    """Exec Flower, or say why it isn't running."""
    if not settings.FLOWER_BASIC_AUTH:
        print("Flower not started: set FLOWER_BASIC_AUTH=user:password to run it.")
        return 0
    argv = [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "app.worker",
        "flower",
        f"--port={settings.FLOWER_PORT}",
        "--url_prefix=admin/flower",
        f"--basic_auth={settings.FLOWER_BASIC_AUTH}",
    ]
    os.execv(sys.executable, argv)
    return 0  # not reached


if __name__ == "__main__":
    sys.exit(main())
