"""The key manager and master-key rotation (D-58); the registry's mode rules (D-59)."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import DecryptionError, decrypt, encrypt, generate_master_key
from app.main import include_dev_routes
from app.models.admin import AdminRole, AdminUser
from app.models.agents import Agent, AgentStatus
from app.models.payments import KeyAlgorithm, ManagedKey
from app.models.users import User, UserRole, UserStatus
from app.payments import registry
from app.payments.core.enums import Chain, NetworkMode, ProviderKind
from app.payments.keys.local import LocalKeyManager, key_context, verify
from app.payments.keys.rotation import rotate_master_key


@pytest.mark.parametrize("algorithm", list(KeyAlgorithm))
async def test_keys_sign_and_never_store_the_secret_in_clear(
    db: AsyncSession, algorithm: KeyAlgorithm
) -> None:
    keys = LocalKeyManager()
    ref = await keys.create_key(db, "test", algorithm)

    signature = await keys.sign(db, ref.id, b"payload")

    assert verify(algorithm, ref.public_key, b"payload", signature)
    assert not verify(algorithm, ref.public_key, b"other", signature)
    row = await db.get(ManagedKey, ref.id)
    assert row is not None and row.encrypted_secret.startswith("v1.")
    assert (await keys.public_key(db, ref.id)).public_key == ref.public_key


async def test_rotation_moves_every_secret_to_the_new_master_key(db: AsyncSession) -> None:
    keys = LocalKeyManager()
    ref = await keys.create_key(db, "test", KeyAlgorithm.ED25519)
    owner = User(email="o@x.com", role=UserRole.BUYER, status=UserStatus.ACTIVE)
    db.add(owner)
    await db.flush()
    agent = Agent(
        owner_id=owner.id,
        name="A",
        slug="a",
        description="d",
        base_url="https://a.example",
        status=AgentStatus.ACTIVE,
    )
    agent.orchestrator_api_key = "agent-key"
    admin = AdminUser(email="a@x.com", password_hash="x", role=AdminRole.OPS)
    db.add_all([agent, admin])
    await db.flush()
    admin.totp_secret_encrypted = encrypt(b"TOTPSECRET", context=f"admin_totp:{admin.id}")
    await db.flush()
    new_key = generate_master_key()

    report = await rotate_master_key(db, old_key=settings.KEY_MASTER_KEY, new_key=new_key)

    assert (report.managed_keys, report.admin_totp, report.agent_keys) == (1, 1, 1)
    row = await db.get(ManagedKey, ref.id)
    assert row is not None and row.key_version == 2 and row.rotated_at is not None
    decrypt(row.encrypted_secret, context=key_context(ref.id), master_key=new_key)
    with pytest.raises(DecryptionError):
        decrypt(row.encrypted_secret, context=key_context(ref.id))
    assert (
        decrypt(
            agent.orchestrator_key_encrypted, context="agent.orchestrator_key", master_key=new_key
        )
        == b"agent-key"
    )
    assert admin.totp_secret_encrypted is not None
    assert (
        decrypt(admin.totp_secret_encrypted, context=f"admin_totp:{admin.id}", master_key=new_key)
        == b"TOTPSECRET"
    )


# ── Registry ──────────────────────────────────────────────────────────────────


def test_local_mode_simulates_every_chain() -> None:
    assert registry.enabled_chains() == [Chain.ARC, Chain.SOLANA, Chain.STELLAR]
    for chain in Chain:
        assert registry.get_gateway(chain).config.provider == ProviderKind.SIMULATED
    registry.check_chain_configs()


def test_testnet_refuses_a_simulated_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    real = registry.all_configs()
    patched = {chain: dict(modes) for chain, modes in real.items()}
    patched[Chain.ARC][NetworkMode.TESTNET] = dataclasses.replace(
        real[Chain.ARC][NetworkMode.TESTNET], provider=ProviderKind.SIMULATED
    )
    monkeypatch.setattr(registry, "all_configs", lambda: patched)
    monkeypatch.setattr(settings, "ENABLED_CHAINS", "ARC")

    with pytest.raises(registry.ChainConfigError, match="only allowed in LOCAL and DEMO"):
        registry.check_chain_configs(NetworkMode.TESTNET)


def test_endpoints_and_keys_must_match_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENABLED_CHAINS", "ARC,SOLANA,STELLAR")
    monkeypatch.setattr(settings, "CIRCLE_WALLET_SET_ID", "set-1")
    monkeypatch.setattr(settings, "CIRCLE_API_KEY", "LIVE_API_KEY:abc:def")
    monkeypatch.setattr(settings, "SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    monkeypatch.setattr(settings, "STELLAR_HORIZON_URL", "https://horizon.stellar.org")
    with pytest.raises(registry.ChainConfigError) as testnet:
        registry.check_chain_configs(NetworkMode.TESTNET)
    message = str(testnet.value)
    assert "TEST_API_KEY:… key in TESTNET" in message
    assert "devnet RPC in TESTNET" in message and "testnet Horizon in TESTNET" in message
    registry.check_chain_configs(NetworkMode.MAINNET)

    monkeypatch.setattr(settings, "CIRCLE_API_KEY", "TEST_API_KEY:abc:def")
    monkeypatch.setattr(settings, "SOLANA_RPC_URL", "https://api.devnet.solana.com")
    monkeypatch.setattr(settings, "STELLAR_HORIZON_URL", "https://horizon-testnet.stellar.org")
    registry.check_chain_configs(NetworkMode.TESTNET)
    with pytest.raises(registry.ChainConfigError, match="LIVE_API_KEY:… key in MAINNET"):
        registry.check_chain_configs(NetworkMode.MAINNET)


def test_stellar_runs_on_its_own_provider_outside_simulation() -> None:
    assert registry.chain_config(Chain.STELLAR, NetworkMode.TESTNET).provider == (
        ProviderKind.STELLAR_LOCAL
    )
    assert Chain.STELLAR in registry.enabled_chains(NetworkMode.TESTNET)
    assert Chain.STELLAR in registry.enabled_chains(NetworkMode.DEMO)


def test_dev_routes_are_only_mounted_when_simulating(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.TESTNET)
    testnet_app = FastAPI()
    include_dev_routes(testnet_app)
    assert not [r for r in testnet_app.routes if "/dev/" in getattr(r, "path", "")]

    monkeypatch.setattr(settings, "NETWORK_MODE", NetworkMode.DEMO)
    demo_app = FastAPI()
    include_dev_routes(demo_app)
    assert {r.path for r in demo_app.routes if "/dev/" in getattr(r, "path", "")} == {
        "/api/dev/simulate/deposit",
        "/api/dev/simulate/fund",
        "/api/dev/simulate/trustline",
        "/api/dev/sessions",
        "/api/dev/sessions/{session_id}/agent",
    }
