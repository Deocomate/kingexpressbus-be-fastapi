"""Per-booking email history: what gets recorded and what the admin API returns."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiosmtplib
import pytest
from sqlalchemy import delete

from app.core.config import Settings
from app.infrastructure.mail import mail_queue
from app.infrastructure.mail.mail_sender import RecordingMailSender, SmtpMailSender
from app.infrastructure.persistence.models import BookingMailLog, MailJob
from app.infrastructure.persistence.session import AsyncSessionLocal
from app.presentation.api.v1.admin.bookings import bookings_query

CUSTOMER, OFFICE = "guest@example.com", "office@example.com"


def _job(attempts: int = 1, booking_id: int | None = 7) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        attempts=attempts,
        payload={
            "to": [CUSTOMER, OFFICE],
            "subject": "S",
            "html": "h",
            "booking_id": booking_id,
            "kind": "cancellation",
        },
    )


def _db() -> AsyncMock:
    db = AsyncMock()
    db.add = MagicMock()
    return db


def _logged(db: AsyncMock) -> list[BookingMailLog]:
    return [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], BookingMailLog)]


async def test_sent_mail_is_recorded_for_the_customer() -> None:
    db = _db()
    assert await mail_queue.process_mail_job(
        db, _job(), settings=Settings(), sender=RecordingMailSender()
    )
    [log] = _logged(db)
    assert (log.booking_id, log.kind, log.recipient, log.status) == (
        7, "cancellation", CUSTOMER, "sent"
    )
    assert log.created_at is not None


async def test_missing_smtp_login_is_not_recorded_as_sent() -> None:
    db = _db()
    settings = Settings(mail_username="", mail_password="")
    ok = await mail_queue.process_mail_job(
        db, _job(), settings=settings, sender=SmtpMailSender(settings)
    )
    assert ok is False
    assert [log.status for log in _logged(db)] == ["skipped"]


async def test_refused_customer_address_is_failed(monkeypatch) -> None:
    # The office copy was accepted, so aiosmtplib does not raise.
    monkeypatch.setattr(
        aiosmtplib, "send", AsyncMock(return_value=({CUSTOMER: "550 no such user"}, "OK"))
    )
    settings = Settings(
        app_env="production", mail_username="u@example.com", mail_password="p"
    )
    db = _db()
    await mail_queue.process_mail_job(
        db, _job(), settings=settings, sender=SmtpMailSender(settings)
    )
    [log] = _logged(db)
    assert log.status == "failed"
    assert "550" in log.error


@pytest.mark.parametrize("attempts, statuses", [(1, []), (3, ["failed"])])
async def test_failure_is_recorded_only_when_final(attempts, statuses) -> None:
    db = _db()
    await mail_queue.fail_or_retry_mail_job(
        db, _job(attempts), error="smtp down", settings=Settings(mail_max_attempts=3)
    )
    assert [log.status for log in _logged(db)] == statuses


async def test_mail_without_booking_is_not_recorded() -> None:
    db = _db()
    await mail_queue.complete_mail_job(db, _job(booking_id=None))
    assert _logged(db) == []


async def test_admin_reads_queued_and_finished_mail(admin_client, monkeypatch) -> None:
    booking_id = 987654
    monkeypatch.setattr(
        bookings_query.booking_query,
        "get_booking_by_id",
        AsyncMock(return_value=SimpleNamespace(id=booking_id)),
    )
    url = f"/api/v1/admin/bookings/{booking_id}/emails"
    async with AsyncSessionLocal() as db:
        await db.execute(delete(MailJob))
        await db.commit()
        job = await mail_queue.enqueue_mail_job(
            db, to=[CUSTOMER], subject="S", html="h",
            booking_id=booking_id, kind="confirmation",
        )
        assert [r["status"] for r in (await admin_client.get(url)).json()] == ["pending"]

        await mail_queue.complete_mail_job(db, job)
        await mail_queue.enqueue_mail_job(
            db, to=[CUSTOMER], subject="S", html="h",
            booking_id=booking_id, kind="cancellation",
        )
    rows = (await admin_client.get(url)).json()
    assert [(r["kind"], r["status"]) for r in rows] == [
        ("cancellation", "pending"),
        ("confirmation", "sent"),
    ]
    assert rows[1]["at"].endswith("Z")
    async with AsyncSessionLocal() as db:
        await db.execute(delete(MailJob))
        await db.execute(delete(BookingMailLog))
        await db.commit()
