"""Only the notification layer builds or sends email (Phase 3 acceptance)."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

EMAIL_MACHINERY = {
    "resend",
    "app.notifications.email",
    "app.notifications.email_transports",
    "app.notifications.providers",
}
# The startup check resolves the transport; the delivery task runs EmailService.
ALLOWED = {APP / "core" / "startup.py", APP / "tasks" / "notification_tasks.py"}


def _imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_no_module_outside_notifications_sends_email() -> None:
    offenders = {
        str(path.relative_to(APP)): sorted(_imported_modules(path) & EMAIL_MACHINERY)
        for path in APP.rglob("*.py")
        if "notifications" not in path.relative_to(APP).parts[:1] and path not in ALLOWED
    }
    assert {path: mods for path, mods in offenders.items() if mods} == {}
