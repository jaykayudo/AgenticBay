"""Email transport selection and the console transport (D-62)."""

from __future__ import annotations

import io

import pytest

from app.core.config import settings
from app.core.modes import NetworkMode
from app.core.startup import StartupCheckError
from app.main import app, lifespan
from app.notifications.email_transports import (
    ConsoleEmailTransport,
    EmailMessage,
    ResendEmailTransport,
)
from app.notifications.providers import (
    EmailConfigurationError,
    build_email_transport,
    get_email_transport,
)


def _config(*, console: bool, key: str, mode: NetworkMode = NetworkMode.LOCAL):
    return settings.model_copy(
        update={"USE_CONSOLE_DELIVERY": console, "RESEND_API_KEY": key, "NETWORK_MODE": mode}
    )


def test_console_flag_selects_console_even_with_a_resend_key() -> None:
    transport = build_email_transport(_config(console=True, key="re_live_key"))
    assert isinstance(transport, ConsoleEmailTransport)


def test_resend_selected_when_flag_off_and_key_set() -> None:
    transport = build_email_transport(_config(console=False, key="re_live_key"))
    assert isinstance(transport, ResendEmailTransport)


def test_flag_off_without_key_refuses_to_build() -> None:
    with pytest.raises(EmailConfigurationError, match="USE_CONSOLE_DELIVERY"):
        build_email_transport(_config(console=False, key=""))


@pytest.mark.parametrize("mode", [NetworkMode.LOCAL, NetworkMode.DEMO, NetworkMode.TESTNET])
def test_console_is_allowed_outside_mainnet(mode: NetworkMode) -> None:
    assert isinstance(
        build_email_transport(_config(console=True, key="", mode=mode)), ConsoleEmailTransport
    )


def test_console_is_refused_in_mainnet() -> None:
    with pytest.raises(EmailConfigurationError, match="MAINNET"):
        build_email_transport(_config(console=True, key="re_key", mode=NetworkMode.MAINNET))


def test_console_selection_logs_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="app.notifications.providers"):
        build_email_transport(_config(console=True, key=""))
    assert "Email delivery: CONSOLE" in caplog.text


def test_get_email_transport_is_resolved_once() -> None:
    get_email_transport.cache_clear()
    try:
        assert get_email_transport() is get_email_transport()
    finally:
        get_email_transport.cache_clear()


async def test_console_transport_prints_headers_and_full_text() -> None:
    stream = io.StringIO()
    message = EmailMessage(
        to=["a@example.com", "b@example.com"],
        subject="Your sign-in code",
        text="Your code is 123456",
        html="<p>Your code is 123456</p>",
    )

    await ConsoleEmailTransport(stream=stream).send(message)

    out = stream.getvalue()
    assert f"From:    {settings.EMAIL_FROM_ADDRESS}" in out
    assert "To:      a@example.com, b@example.com" in out
    assert "Subject: Your sign-in code" in out
    assert "Your code is 123456" in out
    assert "HTML:    26 chars (not shown)" in out
    assert "<p>" not in out


async def test_console_transport_defaults_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    await ConsoleEmailTransport().send(EmailMessage(to=["a@example.com"], subject="s", text="body"))
    assert "body" in capsys.readouterr().out


async def test_app_refuses_to_start_without_email_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "USE_CONSOLE_DELIVERY", False)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    get_email_transport.cache_clear()
    try:
        with pytest.raises(StartupCheckError, match="USE_CONSOLE_DELIVERY"):
            async with lifespan(app):
                pass
    finally:
        get_email_transport.cache_clear()
