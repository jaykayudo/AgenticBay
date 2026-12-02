"""Per-mode env files are layered on .env (D-59)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings, _env_files


def test_without_env_mode_only_dotenv_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV_MODE", raising=False)
    assert _env_files() == (".env",)


def test_env_mode_adds_the_mode_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV_MODE", " Demo ")
    assert _env_files() == (".env", ".env.demo")


def test_mode_file_overrides_shared_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("NETWORK_MODE=LOCAL\nREDIS_URL=redis://localhost:6379/0\n")
    (tmp_path / ".env.demo").write_text("NETWORK_MODE=DEMO\nREDIS_URL=redis://localhost:6379/1\n")
    for name in ("NETWORK_MODE", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)

    config = Settings(_env_file=(".env", ".env.demo"))  # type: ignore[call-arg]

    assert config.NETWORK_MODE == "DEMO"
    assert config.REDIS_URL == "redis://localhost:6379/1"
