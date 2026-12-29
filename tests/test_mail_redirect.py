"""Local / test mail must never reach customers or the company's real inbox."""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.infrastructure.mail import mail_sender

RECIPIENTS = ["guest@example.com", "admin@example.com"]


async def _send(monkeypatch, **overrides):
    sent = []

    async def fake_send(message, **_kwargs):
        sent.append(message)
        return {}, "OK"

    monkeypatch.setattr(mail_sender.aiosmtplib, "send", fake_send)
    settings = Settings(
        _env_file=None,
        jwt_secret="j" * 40,
        success_url_signing_key="s" * 40,
        mail_username="booking@example.com",
        mail_password="x",
        **{"mail_from": "", "mail_test_recipient": "", **overrides},
    )
    await mail_sender.SmtpMailSender(settings).send(to=RECIPIENTS, subject="S", html="<p>x</p>")
    return sent[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["local", "test"])
async def test_local_mail_goes_to_the_sender_inbox(monkeypatch, env) -> None:
    message = await _send(monkeypatch, app_env=env)
    assert message["To"] == "booking@example.com"
    assert message["Subject"] == "[TEST] S"
    assert message["X-Original-To"] == ", ".join(RECIPIENTS)


@pytest.mark.asyncio
async def test_test_recipient_overrides_the_sender_inbox(monkeypatch) -> None:
    message = await _send(monkeypatch, app_env="local", mail_test_recipient="qa@example.com")
    assert message["To"] == "qa@example.com"


@pytest.mark.asyncio
async def test_production_mail_is_untouched(monkeypatch) -> None:
    message = await _send(
        monkeypatch, app_env="production", mail_test_recipient="qa@example.com"
    )
    assert message["To"] == ", ".join(RECIPIENTS)
    assert message["Subject"] == "S"
    assert message["X-Original-To"] is None
