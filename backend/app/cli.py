"""Operator commands: `uv run python -m app.cli <command>`.

reindex-status                Copy every agent's status into the search index.
reindex-embeddings [--all] [--batch-size N]
                              Re-embed index rows made with another model than
                              EMBEDDING_MODEL (--all: every row). Run after changing it.
settings list                 Every platform setting: value, default, description.
settings get KEY              One setting's current value (JSON).
settings set KEY JSON [--reason TEXT]
                              Validate and store a value; recorded in history.
outbox failed                 Outbox events that were given up (failed_at set).
outbox retry EVENT_ID         Put a failed event back to pending, due now.
keys generate-master-key      Print a new KEY_MASTER_KEY (AES-256-GCM, C-4).
notifications vapid-keys      Print a new VAPID key pair for Web Push.
admin list                    Every admin account with role and status.
admin create EMAIL --role R [--password-stdin]
                              Create an admin (R: SUPERADMIN | OPS | FINANCE). At most two
                              superadmins. Without --password-stdin it prompts.
admin promote-superadmin EMAIL
admin demote EMAIL --role R   R: OPS | FINANCE.
admin deactivate EMAIL        Ends all sessions; a superadmin's slot is freed.
admin reset-totp EMAIL        Clears TOTP and recovery codes; re-enrol at next login.
Superadmins are created, promoted, demoted and removed only here (D-60).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
import uuid
from collections.abc import Coroutine
from typing import Any

from sqlalchemy import select

from app.admin import accounts
from app.auth.passwords import PasswordPolicyError
from app.core.crypto import generate_master_key
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    SettingValidationError,
    UnknownSettingError,
    platform_settings,
)
from app.models.admin import AdminRole, AdminUser
from app.notifications.push import generate_vapid_keys
from app.outbox.dispatcher import list_failed, retry_failed
from app.services.agent_index_service import RESYNC_ALL_STATUSES, reindex_embeddings


async def reindex_status() -> int:
    """Resync agent_embeddings.status from agents.status; prints how many rows changed."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(RESYNC_ALL_STATUSES)
        await db.commit()
    changed = int(getattr(result, "rowcount", 0) or 0)
    print(f"reindex-status: {changed} index row(s) updated")
    return 0


async def reindex_embeddings_command(include_current: bool, batch_size: int) -> int:
    """Re-embed stale index rows with the current embedding model; prints the count."""
    report = await reindex_embeddings(include_current=include_current, batch_size=batch_size)
    dimension = f", dimension {report.dimension}" if report.dimension else ""
    print(f"reindex-embeddings: {report.updated} row(s) re-embedded with {report.model}{dimension}")
    return 0


async def settings_list() -> int:
    """Print every declared setting with its current value and default."""
    async with AsyncSessionLocal() as db:
        overrides = await platform_settings.overrides(db)
    for setting in platform_settings.declared():
        stored = setting.key in overrides
        value = overrides[setting.key] if stored else setting.default
        source = "set" if stored else "default"
        print(
            f"{setting.key} = {json.dumps(value)}  ({source}; default {json.dumps(setting.default)})"
        )
        print(f"    {setting.description}")
    return 0


async def settings_get(key: str) -> int:
    """Print one setting's current value as JSON."""
    setting = platform_settings.lookup(key)
    async with AsyncSessionLocal() as db:
        print(json.dumps(await platform_settings.get(db, setting)))
    return 0


async def settings_set(key: str, raw_value: str, reason: str | None) -> int:
    """Validate a JSON value and store it with history."""
    setting = platform_settings.lookup(key)
    try:
        value = json.loads(raw_value)
    except json.JSONDecodeError:
        value = raw_value  # allow bare strings
    async with AsyncSessionLocal() as db:
        stored = await platform_settings.set(db, setting, value, reason=reason)
    print(f"{key} = {json.dumps(stored)}")
    return 0


async def outbox_failed() -> int:
    """Print every failed outbox event."""
    events = await list_failed()
    for item in events:
        print(
            f"{item.id}  {item.event_type}  {item.aggregate_type}:{item.aggregate_id}  "
            f"attempts={item.attempts}  failed_at={item.failed_at:%Y-%m-%d %H:%M:%S}"
        )
        print(f"    {item.last_error}")
    print(f"{len(events)} failed event(s)")
    return 0


async def outbox_retry(event_id: str) -> int:
    """Reset one failed event so the dispatcher runs it again."""
    if await retry_failed(uuid.UUID(event_id)):
        print(f"{event_id} is pending again")
        return 0
    print(f"{event_id} is not a failed outbox event", file=sys.stderr)
    return 1


async def keys_generate_master_key() -> int:
    """Print a new random master key; store it per mode, never in git."""
    print(generate_master_key())
    return 0


async def notifications_vapid_keys() -> int:
    """Print a new VAPID key pair as env lines."""
    public, private = generate_vapid_keys()
    print(f"VAPID_PUBLIC_KEY={public}")
    print(f"VAPID_PRIVATE_KEY={private}")
    print("VAPID_SUBJECT=mailto:ops@example.com")
    return 0


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise accounts.AdminAccountError("The passwords don't match.")
    return first


async def admin_list() -> int:
    """Print every admin account."""
    async with AsyncSessionLocal() as db:
        admins = list(await db.scalars(select(AdminUser).order_by(AdminUser.created_at)))
    for admin in admins:
        slot = f" slot={admin.superadmin_slot}" if admin.superadmin_slot else ""
        state = "active" if admin.is_active else "deactivated"
        totp = "totp" if admin.totp_enabled_at else "no-totp"
        print(f"{admin.email}  {admin.role.value}{slot}  {state}  {totp}")
    print(f"{len(admins)} admin(s)")
    return 0


async def admin_create(email: str, role: str, password: str) -> int:
    """Create an admin from the CLI."""
    async with AsyncSessionLocal() as db:
        admin = await accounts.create_admin(
            db, email=email, password=password, role=AdminRole(role), actor_id=None, via="cli"
        )
        await db.commit()
    print(f"created {admin.email} ({admin.role.value}); they enrol TOTP at first sign-in")
    return 0


async def admin_change(action: str, email: str, role: str | None = None) -> int:
    """promote-superadmin, demote, deactivate or reset-totp one admin."""
    async with AsyncSessionLocal() as db:
        admin = await accounts.get_admin(db, email=email)
        if action == "promote-superadmin":
            await accounts.set_role(db, admin, AdminRole.SUPERADMIN, actor_id=None, via="cli")
        elif action == "demote":
            await accounts.set_role(db, admin, AdminRole(role or "OPS"), actor_id=None, via="cli")
        elif action == "deactivate":
            await accounts.deactivate(db, admin, actor_id=None, via="cli")
        else:
            await accounts.reset_totp(db, admin, actor_id=None, via="cli")
        await db.commit()
    print(f"{action}: done for {admin.email}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("reindex-status")
    reindex_cmd = commands.add_parser("reindex-embeddings")
    reindex_cmd.add_argument("--all", action="store_true", dest="include_current")
    reindex_cmd.add_argument("--batch-size", type=int, default=64)
    settings_cmd = commands.add_parser("settings").add_subparsers(dest="action", required=True)
    settings_cmd.add_parser("list")
    get_cmd = settings_cmd.add_parser("get")
    get_cmd.add_argument("key")
    set_cmd = settings_cmd.add_parser("set")
    set_cmd.add_argument("key")
    set_cmd.add_argument(
        "value", help='JSON, for example 500 or \'{"STELLAR": {"USDC": "1000000"}}\''
    )
    set_cmd.add_argument("--reason")
    keys_cmd = commands.add_parser("keys").add_subparsers(dest="action", required=True)
    keys_cmd.add_parser("generate-master-key")
    notifications_cmd = commands.add_parser("notifications").add_subparsers(
        dest="action", required=True
    )
    notifications_cmd.add_parser("vapid-keys")
    admin_cmd = commands.add_parser("admin").add_subparsers(dest="action", required=True)
    admin_cmd.add_parser("list")
    create_cmd = admin_cmd.add_parser("create")
    create_cmd.add_argument("email")
    create_cmd.add_argument("--role", required=True, choices=[r.value for r in AdminRole])
    create_cmd.add_argument("--password-stdin", action="store_true")
    for name in ("promote-superadmin", "deactivate", "reset-totp"):
        admin_cmd.add_parser(name).add_argument("email")
    demote_cmd = admin_cmd.add_parser("demote")
    demote_cmd.add_argument("email")
    demote_cmd.add_argument("--role", required=True, choices=["OPS", "FINANCE"])
    outbox_cmd = commands.add_parser("outbox").add_subparsers(dest="action", required=True)
    outbox_cmd.add_parser("failed")
    retry_cmd = outbox_cmd.add_parser("retry")
    retry_cmd.add_argument("event_id")
    return parser


def _command(args: argparse.Namespace) -> Coroutine[Any, Any, int]:
    if args.command == "reindex-status":
        return reindex_status()
    if args.command == "reindex-embeddings":
        return reindex_embeddings_command(args.include_current, args.batch_size)
    if args.command == "admin":
        if args.action == "list":
            return admin_list()
        if args.action == "create":
            return admin_create(args.email, args.role, _read_password(args.password_stdin))
        return admin_change(args.action, args.email, getattr(args, "role", None))
    if args.command == "notifications":
        return notifications_vapid_keys()
    if args.command == "keys":
        return keys_generate_master_key()
    if args.command == "outbox":
        return outbox_failed() if args.action == "failed" else outbox_retry(args.event_id)
    if args.action == "list":
        return settings_list()
    if args.action == "get":
        return settings_get(args.key)
    return settings_set(args.key, args.value, args.reason)


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run the chosen command; returns the exit code."""
    args = _parser().parse_args(argv)
    try:
        return asyncio.run(_command(args))
    except UnknownSettingError as exc:
        print(f"unknown setting: {exc.args[0]}", file=sys.stderr)
    except SettingValidationError as exc:
        print(f"invalid value: {exc}", file=sys.stderr)
    except PasswordPolicyError as exc:
        print(f"password rejected: {exc}", file=sys.stderr)
    except accounts.AdminAccountError as exc:
        print(f"admin: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
