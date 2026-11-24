"""Operator commands: `uv run python -m app.cli <command>`.

reindex-status                Copy every agent's status into the search index.
settings list                 Every platform setting: value, default, description.
settings get KEY              One setting's current value (JSON).
settings set KEY JSON [--reason TEXT]
                              Validate and store a value; recorded in history.
outbox failed                 Outbox events that were given up (failed_at set).
outbox retry EVENT_ID         Put a failed event back to pending, due now.
keys generate-master-key      Print a new KEY_MASTER_KEY (AES-256-GCM, C-4).
notifications vapid-keys      Print a new VAPID key pair for Web Push.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import Coroutine
from typing import Any

from app.core.crypto import generate_master_key
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    SettingValidationError,
    UnknownSettingError,
    platform_settings,
)
from app.notifications.push import generate_vapid_keys
from app.outbox.dispatcher import list_failed, retry_failed
from app.services.agent_index_service import RESYNC_ALL_STATUSES


async def reindex_status() -> int:
    """Resync agent_embeddings.status from agents.status; prints how many rows changed."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(RESYNC_ALL_STATUSES)
        await db.commit()
    changed = int(getattr(result, "rowcount", 0) or 0)
    print(f"reindex-status: {changed} index row(s) updated")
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("reindex-status")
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
    outbox_cmd = commands.add_parser("outbox").add_subparsers(dest="action", required=True)
    outbox_cmd.add_parser("failed")
    retry_cmd = outbox_cmd.add_parser("retry")
    retry_cmd.add_argument("event_id")
    return parser


def _command(args: argparse.Namespace) -> Coroutine[Any, Any, int]:
    if args.command == "reindex-status":
        return reindex_status()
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
    return 2


if __name__ == "__main__":
    sys.exit(main())
