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
keys rotate-master            Re-encrypt every secret under a new master key read from
                              stdin (managed keys, admin TOTP, agent keys). Then set
                              KEY_MASTER_KEY to it and restart every process.
wallets bootstrap-platform --chain C
                              Create the chain's FEES and GAS wallets (idempotent).
wallets bootstrap-escrow --chain C --count N
                              Add N pooled escrow addresses (Arc, Solana) or create the
                              shared escrow account (Stellar).
circle register-entity-secret [--env-file PATH] [--recovery-dir DIR] [--print-only]
                              Generate a CIRCLE_ENTITY_SECRET, register it with Circle (once
                              per account: it can't be re-registered), save the recovery file
                              and append the secret to the env file (default .env).
circle entity-secret-ciphertext [--secret-stdin]
                              Print a new entity secret and its ciphertext (for a reset in the
                              Circle Console). --secret-stdin: encrypt a saved secret instead.
                              Each ciphertext is single-use; rerun for a fresh one.
circle create-wallet-set [--name NAME] [--force]
                              Create a Circle wallet set and print CIRCLE_WALLET_SET_ID. One per
                              deployment; --force creates another when one is already set.
stellar bootstrap-local       LOCAL with STELLAR_LOCAL_HORIZON: the test USDC issuer, then the
                              FEES, GAS and escrow accounts (funded, trusting USDC). Rerun
                              after the quickstart container restarts.
stellar open-accounts         (Re)open every Stellar platform and escrow account.
stellar mint ADDRESS AMOUNT   LOCAL: the issuer pays AMOUNT USDC to ADDRESS.
agents notify-missing-payout  Tell owners of ACTIVE agents without a READY payout address.
agents approve AGENT_ID       Approve a PENDING listing (as the admin API does; audited as CLI).
agents reject AGENT_ID --reason TEXT
                              Reject a PENDING listing with the reason the owner sees.
demo seed-marketplace         LOCAL and DEMO: add demo agents for the agents page (idempotent).
                              Browse only: they aren't in search and can't be connected to.
notifications vapid-keys      Print a new VAPID key pair for Web Push.
market status                 The price feed: provider, last refresh, quotes and their age.
market refresh                Refresh the USD quotes now (one provider call, 1 credit).
market check-ids              Confirm the CoinMarketCap ids of USDC, XLM and SOL (1 credit).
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
import os
import re
import secrets
import sys
import uuid
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.admin import accounts
from app.auth.passwords import PasswordPolicyError
from app.core.config import settings
from app.core.crypto import CryptoConfigError, check_master_key, generate_master_key
from app.core.database import AsyncSessionLocal
from app.core.platform_settings import (
    SettingValidationError,
    UnknownSettingError,
    platform_settings,
)
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent, AgentStatus
from app.models.payments import CustodyWallet
from app.notifications.push import generate_vapid_keys
from app.notifications.sender import NotificationSender
from app.outbox.dispatcher import list_failed, retry_failed
from app.payments.core.enums import Chain
from app.payments.custody.service import (
    SIMULATED_GAS_TOKENS,
    bootstrap_escrow,
    bootstrap_platform,
    fund_simulated_gas,
)
from app.payments.keys.rotation import rotate_master_key
from app.payments.payout import payable_chains
from app.payments.registry import ChainConfigError, ChainUnavailableError, chain_config
from app.services.agent_index_service import RESYNC_ALL_STATUSES, reindex_embeddings
from app.services.demo_seed import SeedRefusedError, seed_marketplace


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


async def keys_rotate_master(new_key: str) -> int:
    """Re-encrypt every secret from KEY_MASTER_KEY to `new_key` in one transaction."""
    check_master_key(new_key)
    async with AsyncSessionLocal() as db:
        report = await rotate_master_key(db, old_key=settings.KEY_MASTER_KEY, new_key=new_key)
        await db.commit()
    print(
        f"rotated: {report.managed_keys} managed key(s), {report.admin_totp} admin TOTP "
        f"secret(s), {report.agent_keys} agent key(s). Set KEY_MASTER_KEY to the new key and "
        "restart every process now."
    )
    return 0


async def wallets_bootstrap(action: str, chain: str, count: int) -> int:
    """Create platform or escrow wallets on a chain."""
    target = Chain(chain.upper())
    async with AsyncSessionLocal() as db:
        if action == "bootstrap-platform":
            platform = await bootstrap_platform(db, target)
            if await fund_simulated_gas(db, target, platform):
                native = chain_config(target).native_token.symbol.value
                print(f"{target} GAS funded with {SIMULATED_GAS_TOKENS} {native} (simulated)")
            await db.commit()
            for wallet in platform:
                custody = await db.get(CustodyWallet, wallet.custody_wallet_id)
                print(f"{target} {wallet.purpose.value}: {custody.address if custody else '?'}")
            return 0
        escrow = await bootstrap_escrow(db, target, count)
        await db.commit()
        for pool_wallet in escrow:
            custody = await db.get(CustodyWallet, pool_wallet.custody_wallet_id)
            print(
                f"{target} escrow ({pool_wallet.escrow_kind.value}): {custody.address if custody else '?'}"
            )
    return 0


_ENTITY_SECRET_LINE = re.compile(r"^\s*CIRCLE_ENTITY_SECRET\s*=\s*\S", re.MULTILINE)


async def circle_register_entity_secret(
    env_file: str, recovery_dir: str, *, print_only: bool
) -> int:
    """Generate an entity secret, register it with Circle and store it (see the module doc).

    Registration can't be undone or repeated, so everything that could fail locally is
    checked first, and the secret is printed if it can't be written to the env file.
    """
    import circle.web3.utils as circle_utils  # noqa: PLC0415

    if not settings.CIRCLE_API_KEY:
        print("error: CIRCLE_API_KEY is required; set it in the env first.", file=sys.stderr)
        return 1
    if settings.CIRCLE_ENTITY_SECRET:
        print(
            "error: CIRCLE_ENTITY_SECRET is already set; refusing to register another one.",
            file=sys.stderr,
        )
        return 1
    env_path = Path(env_file)
    if not print_only:
        existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        if _ENTITY_SECRET_LINE.search(existing):
            print(
                f"error: {env_path} already has CIRCLE_ENTITY_SECRET; refusing to overwrite it.",
                file=sys.stderr,
            )
            return 1
        if not os.access(env_path if env_path.exists() else env_path.parent, os.W_OK):
            print(f"error: {env_path} isn't writable.", file=sys.stderr)
            return 1

    recovery_path = Path(recovery_dir).resolve()
    recovery_path.mkdir(mode=0o700, parents=True, exist_ok=True)

    entity_secret = secrets.token_hex(32)
    # The SDK swallows HTTP errors (prints them and returns None), including 409 when the
    # account already has a registered secret.
    result = await asyncio.to_thread(
        circle_utils.register_entity_secret_ciphertext,
        api_key=settings.CIRCLE_API_KEY,
        entity_secret=entity_secret,
        recoveryFileDownloadPath=str(recovery_path),
        base_url=settings.CIRCLE_BASE_URL,
    )
    if not result:
        print("error: Circle didn't register the entity secret (see above).", file=sys.stderr)
        return 1
    if "recoveryFile" not in (result.get("data") or {}):
        print(
            "warning: no recovery file was saved; download one from the Circle console now.",
            file=sys.stderr,
        )
    else:
        print(f"Recovery file saved in {recovery_path}: keep it offline, never in git.")

    line = f"CIRCLE_ENTITY_SECRET={entity_secret}"
    if print_only:
        print(f"Add this to the backend env:\n{line}")
        return 0
    try:
        with env_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n{line}\n")
    except OSError as exc:
        print(f"error: couldn't write {env_path} ({exc}). Save this now:\n{line}", file=sys.stderr)
        return 1
    print(f"CIRCLE_ENTITY_SECRET added to {env_path}")
    return 0


async def circle_entity_secret_ciphertext(secret_from_stdin: bool) -> int:
    """Print an entity secret and its ciphertext, encrypted with the account's public key."""
    import circle.web3.utils as circle_utils  # noqa: PLC0415

    if not settings.CIRCLE_API_KEY:
        print("error: CIRCLE_API_KEY is required; set it in the env first.", file=sys.stderr)
        return 1
    if secret_from_stdin:
        entity_secret = sys.stdin.readline().strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", entity_secret):
            print("error: the entity secret must be 64 hex characters.", file=sys.stderr)
            return 1
    else:
        entity_secret = secrets.token_hex(32)
    try:
        ciphertext = await asyncio.to_thread(
            circle_utils.generate_entity_secret_ciphertext, settings.CIRCLE_API_KEY, entity_secret
        )
    except Exception as exc:  # noqa: BLE001 - the SDK raises bare Exception (public key fetch)
        print(f"error: couldn't encrypt the entity secret ({exc}).", file=sys.stderr)
        return 1
    if not secret_from_stdin:
        print("New secret: save it before you submit the ciphertext.")
        print(f"CIRCLE_ENTITY_SECRET={entity_secret}")
    print(f"Ciphertext (single-use):\n{ciphertext}")
    return 0


async def circle_create_wallet_set(name: str | None, *, force: bool) -> int:
    """Create a wallet set (needs CIRCLE_API_KEY and a registered CIRCLE_ENTITY_SECRET)."""
    from app.payments.providers.circle.client import CircleClient  # noqa: PLC0415

    missing = [
        key for key in ("CIRCLE_API_KEY", "CIRCLE_ENTITY_SECRET") if not getattr(settings, key)
    ]
    if missing:
        print(f"error: {', '.join(missing)} must be set first.", file=sys.stderr)
        return 1
    if settings.CIRCLE_WALLET_SET_ID and not force:
        print(
            f"error: CIRCLE_WALLET_SET_ID is already set ({settings.CIRCLE_WALLET_SET_ID}). "
            "Wallets are created in it; pass --force to create another set anyway.",
            file=sys.stderr,
        )
        return 1
    set_name = name or f"{settings.APP_NAME} {settings.NETWORK_MODE.value}"
    try:
        wallet_set_id = await CircleClient().create_wallet_set(set_name)
    except Exception as exc:  # noqa: BLE001 - the SDK's ApiException carries Circle's reason
        print(f"error: Circle didn't create the wallet set ({exc}).", file=sys.stderr)
        return 1
    print(f"Wallet set {set_name!r} created. Add this to the backend env:")
    print(f"CIRCLE_WALLET_SET_ID={wallet_set_id}")
    return 0


async def stellar_command(action: str, address: str = "", amount: str = "") -> int:
    """LOCAL Stellar (quickstart container): bootstrap, reopen accounts, mint USDC."""
    from app.payments.providers.stellar import local  # noqa: PLC0415
    from app.payments.providers.stellar.horizon import HorizonError  # noqa: PLC0415
    from app.payments.providers.stellar.provider import StellarError  # noqa: PLC0415

    try:
        async with AsyncSessionLocal() as db:
            if action == "bootstrap-local":
                result = await local.bootstrap_local(db)
                if not result.issuer_configured:
                    print(
                        f"USDC issuer: {result.issuer}\n"
                        f"Set STELLAR_USDC_ISSUER={result.issuer} in backend/.env, restart, "
                        "and run this again to open the platform and escrow accounts."
                    )
                    return 1
                print(f"USDC issuer: {result.issuer}")
                for label, account in result.accounts.items():
                    print(f"{label}: {account}")
                return 0
            if action == "open-accounts":
                opened = await local.open_accounts(db)
                await db.commit()
                for label, account in opened.items():
                    print(f"{label}: {account}")
                return 0
            print(await local.mint(db, address, amount))
            return 0
    except (StellarError, HorizonError) as exc:
        print(f"stellar: {exc}", file=sys.stderr)
        return 1


async def agents_review(agent_id: str, *, approve: bool, reason: str) -> int:
    """Approve or reject a PENDING listing from the CLI (until the admin console, Phase 18)."""
    from app.admin import audit  # noqa: PLC0415
    from app.services.review_service import (  # noqa: PLC0415
        AgentReviewNotFoundError,
        AgentReviewStateError,
        ReviewService,
    )

    async with AsyncSessionLocal() as db:
        try:
            agent_uuid = uuid.UUID(agent_id)
            service = ReviewService(db)
            agent = await (
                service.approve_agent(agent_uuid, None)
                if approve
                else service.reject_agent(agent_uuid, None, reason)
            )
        except (ValueError, AgentReviewNotFoundError, AgentReviewStateError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        audit.record(
            db,
            actor_id=None,
            action="agent.approve" if approve else "agent.reject",
            target_type="agent",
            target_id=agent.id,
            before={"status": "PENDING"},
            after={"status": agent.status.value, "reason": reason or None, "via": "cli"},
            ip=None,
        )
        await db.commit()
    print(f"{agent.name}: {agent.status.value}")
    return 0


async def agents_notify_missing_payout() -> int:
    """Notify owners of ACTIVE agents with no payable chain (rollout of Phase 6, A1)."""
    count = 0
    async with AsyncSessionLocal() as db:
        agents = list(await db.scalars(select(Agent).where(Agent.status == AgentStatus.ACTIVE)))
        for agent in agents:
            if await payable_chains(db, agent.id):
                continue
            NotificationSender(db).agent_action_required(
                agent.owner_id,
                agent_id=agent.id,
                agent_name=agent.name,
                action="Add a payout address",
                detail=(
                    "Your agent is hidden from search until it has a payout address that "
                    "can receive USDC on an enabled chain."
                ),
            )
            count += 1
        await db.commit()
    print(f"notified {count} owner(s)")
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


async def market_command(action: str) -> int:
    """Market data (Phase 20): status, a refresh now, or check the coin ids."""
    from app import market_data  # noqa: PLC0415
    from app.market_data import cache as market_cache  # noqa: PLC0415
    from app.market_data.refresh import refresh_quotes  # noqa: PLC0415

    if action == "refresh":
        async with AsyncSessionLocal() as db:
            result = await refresh_quotes(db)
            await db.commit()
        print(json.dumps(result, default=str))
        return 0 if "quotes" in result else 1
    if action == "check-ids":
        provider = market_data.get_provider()
        if provider is None or not hasattr(provider, "get"):
            print(f"needs a CoinMarketCap provider: {market_data.provider_problem() or 'fixed'}")
            return 1
        ids = ",".join(str(i) for i in market_data.ASSETS.values())
        try:
            body = await provider.get("/v1/cryptocurrency/map", {"id": ids})
        except market_data.MarketDataError as exc:
            print(f"error ({exc.kind.value} {exc.code or ''}): {exc}")
            return 1
        finally:
            await provider.aclose()
        found = {int(c["id"]): c.get("symbol") for c in body.get("data") or []}
        ok = all(found.get(coin_id) == asset for asset, coin_id in market_data.ASSETS.items())
        for asset, coin_id in market_data.ASSETS.items():
            print(f"{asset}: id {coin_id} -> {found.get(coin_id, 'missing')}")
        return 0 if ok else 1
    status = await market_cache.read_json(market_cache.STATUS_KEY)
    print(
        f"provider: {settings.MARKET_DATA_PROVIDER} ({market_data.provider_problem() or 'configured'})"
    )
    print(json.dumps(status, indent=2, default=str))
    for asset in market_data.ASSETS:
        stored = await market_cache.read_quote(asset)
        if stored is None:
            print(f"{asset}: no quote")
            continue
        fresh = "fresh" if market_data.is_fresh(stored) else "STALE"
        print(f"{asset}: ${stored.usd} as of {stored.as_of.isoformat()} ({fresh}, {stored.source})")
    return 0


async def demo_seed_marketplace() -> int:
    """Add the demo agents (LOCAL and DEMO only)."""
    try:
        async with AsyncSessionLocal() as db:
            added = await seed_marketplace(db)
    except SeedRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(f"added {added} demo agents")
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
    keys_cmd.add_parser("rotate-master")
    wallets_cmd = commands.add_parser("wallets").add_subparsers(dest="action", required=True)
    for name in ("bootstrap-platform", "bootstrap-escrow"):
        wallet_cmd = wallets_cmd.add_parser(name)
        wallet_cmd.add_argument("--chain", required=True, choices=[c.value for c in Chain])
        wallet_cmd.add_argument("--count", type=int, default=5)
    agents_cmd = commands.add_parser("agents").add_subparsers(dest="action", required=True)
    agents_cmd.add_parser("notify-missing-payout")
    agents_cmd.add_parser("approve").add_argument("agent_id")
    reject_cmd = agents_cmd.add_parser("reject")
    reject_cmd.add_argument("agent_id")
    reject_cmd.add_argument("--reason", required=True)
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
    circle_cmd = commands.add_parser("circle").add_subparsers(dest="action", required=True)
    register_cmd = circle_cmd.add_parser("register-entity-secret")
    register_cmd.add_argument("--env-file", default=".env")
    register_cmd.add_argument("--recovery-dir", default="circle-recovery")
    register_cmd.add_argument(
        "--print-only", action="store_true", help="print the secret instead of writing the env file"
    )
    circle_cmd.add_parser("entity-secret-ciphertext").add_argument(
        "--secret-stdin",
        action="store_true",
        help="read an existing secret (64 hex characters) from stdin instead of generating one",
    )
    wallet_set_cmd = circle_cmd.add_parser("create-wallet-set")
    wallet_set_cmd.add_argument("--name", help='default: "<APP_NAME> <NETWORK_MODE>"')
    wallet_set_cmd.add_argument("--force", action="store_true")
    stellar_cmd = commands.add_parser("stellar").add_subparsers(dest="action", required=True)
    stellar_cmd.add_parser("bootstrap-local")
    stellar_cmd.add_parser("open-accounts")
    mint_cmd = stellar_cmd.add_parser("mint")
    mint_cmd.add_argument("address")
    mint_cmd.add_argument("amount")
    market_cmd = commands.add_parser("market").add_subparsers(dest="action", required=True)
    for action in ("status", "refresh", "check-ids"):
        market_cmd.add_parser(action)
    demo_cmd = commands.add_parser("demo").add_subparsers(dest="action", required=True)
    demo_cmd.add_parser(
        "seed-marketplace",
        help="LOCAL/DEMO: demo agents for the agents page (browse only: not in search, not connectable)",
    )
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
        if args.action == "rotate-master":
            return keys_rotate_master(sys.stdin.readline().strip())
        return keys_generate_master_key()
    if args.command == "wallets":
        return wallets_bootstrap(args.action, args.chain, args.count)
    if args.command == "agents":
        if args.action in ("approve", "reject"):
            return agents_review(
                args.agent_id, approve=args.action == "approve", reason=getattr(args, "reason", "")
            )
        return agents_notify_missing_payout()
    if args.command == "circle":
        if args.action == "entity-secret-ciphertext":
            return circle_entity_secret_ciphertext(args.secret_stdin)
        if args.action == "create-wallet-set":
            return circle_create_wallet_set(args.name, force=args.force)
        return circle_register_entity_secret(
            args.env_file, args.recovery_dir, print_only=args.print_only
        )
    if args.command == "stellar":
        return stellar_command(
            args.action, getattr(args, "address", ""), getattr(args, "amount", "")
        )
    if args.command == "market":
        return market_command(args.action)
    if args.command == "demo":
        return demo_seed_marketplace()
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
    except (CryptoConfigError, ChainConfigError, ChainUnavailableError) as exc:
        print(f"error: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
