"""Mail transport abstraction (Gmail SMTP + test-recording double)."""

from __future__ import annotations

import logging
from email.message import EmailMessage
from typing import Any, NamedTuple, Protocol

import aiosmtplib

from app.core.config import Settings

logger = logging.getLogger(__name__)


class SendProblem(NamedTuple):
    """The first recipient (the customer) did not get the mail, without an error."""

    status: str  # skipped | failed
    reason: str


class MailSender(Protocol):
    async def send(
        self, *, to: list[str], subject: str, html: str
    ) -> SendProblem | None: ...


class SmtpMailSender:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def send(
        self, *, to: list[str], subject: str, html: str
    ) -> SendProblem | None:
        if not self._settings.mail_username or not self._settings.mail_password:
            logger.info(
                "SMTP skipped (missing MAIL_USERNAME/MAIL_PASSWORD)",
                extra={"to": to, "subject": subject},
            )
            return SendProblem("skipped", "SMTP chưa được cấu hình")

        message = EmailMessage()
        # Test bookings use made-up customers and the real admin address: keep
        # them out of both inboxes. Production has no redirect.
        redirect = self._settings.mail_redirect
        if redirect:
            message["X-Original-To"] = ", ".join(to)
            to, subject = [redirect], f"[TEST] {subject}"
        message["From"] = (
            f"{self._settings.mail_from_name} <{self._settings.mail_from}>"
        )
        message["To"] = ", ".join(to)
        message["Subject"] = subject
        message.set_content(html, subtype="html")

        # Raises only when every recipient is refused. No retry for a partly
        # refused message: it would send the office copy again.
        refused, _ = await aiosmtplib.send(
            message,
            hostname=self._settings.mail_host,
            port=self._settings.mail_port,
            username=self._settings.mail_username,
            password=self._settings.mail_password,
            start_tls=self._settings.mail_use_tls,
        )
        if to[0] in refused:
            return SendProblem("failed", f"Máy chủ từ chối địa chỉ: {refused[to[0]]}")
        return None


class RecordingMailSender:
    """Test double that records sends."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, *, to: list[str], subject: str, html: str) -> None:
        self.sent.append({"to": to, "subject": subject, "html": html})


_sender: MailSender | None = None


def get_mail_sender(settings: Settings) -> MailSender:
    if _sender is not None:
        return _sender
    return SmtpMailSender(settings)


def set_mail_sender(sender: MailSender | None) -> None:
    global _sender
    _sender = sender
