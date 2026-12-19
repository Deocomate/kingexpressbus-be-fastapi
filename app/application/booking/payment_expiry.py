"""Bank-transfer payment deadline: confirmed online bookings must be paid in time.

The deadline counts from admin confirmation (when the payment request email
with the QR goes out). Unpaid bookings past it are cancelled, which frees the
seats, and the customer gets a ``payment_expired`` email.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking.booking_shared import _utcnow
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking

logger = logging.getLogger(__name__)


def payment_deadline(booking: Booking, settings: Settings) -> datetime | None:
    """Naive-UTC deadline while the booking is awaiting a bank transfer."""
    if (
        booking.payment_method != "online_banking"
        or booking.status != "confirmed"
        or booking.payment_status == "paid"
        or booking.confirmed_at is None
    ):
        return None
    return booking.confirmed_at + timedelta(minutes=settings.sepay_payment_timeout_minutes)


def as_utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value is not None else None


def is_overdue(booking: Booking, settings: Settings, now: datetime | None = None) -> bool:
    deadline = payment_deadline(booking, settings)
    return deadline is not None and (now or _utcnow()) >= deadline


def is_payment_expired(booking: Booking) -> bool:
    """True when the booking was cancelled because the deadline passed."""
    return notes.notes_contain(booking.notes, notes.NOTE_PAYMENT_EXPIRED_PREFIX)


def attach_payment_state(bookings: Iterable[Booking], settings: Settings) -> None:
    """Expose ``payment_expires_at`` / ``payment_expired`` for admin output."""
    for booking in bookings:
        booking.payment_expires_at = as_utc(payment_deadline(booking, settings))
        booking.payment_expired = is_payment_expired(booking)


async def expire_overdue_payments(
    db: AsyncSession,
    settings: Settings,
    *,
    booking_id: int | None = None,
) -> list[int]:
    """Cancel unpaid online bookings past the deadline; return their ids (flushed)."""
    now = _utcnow()
    minutes = settings.sepay_payment_timeout_minutes
    stmt = select(Booking).where(
        Booking.payment_method == "online_banking",
        Booking.status == "confirmed",
        Booking.payment_status != "paid",
        Booking.confirmed_at.is_not(None),
        Booking.confirmed_at <= now - timedelta(minutes=minutes),
    )
    if booking_id is not None:
        stmt = stmt.where(Booking.id == booking_id)
    rows = (await db.execute(stmt.with_for_update(skip_locked=True))).scalars().all()
    for booking in rows:
        booking.status = "cancelled"
        booking.updated_at = now
        booking.notes = notes.append_note(
            booking.notes,
            f"{notes.NOTE_PAYMENT_EXPIRED_PREFIX}Quá {minutes} phút chưa chuyển khoản"
            " — hệ thống tự động hủy vé",
        )
    if rows:
        await db.flush()
    return [int(b.id) for b in rows]


async def run_payment_expiry(
    db: AsyncSession,
    settings: Settings,
    *,
    booking_id: int | None = None,
) -> list[int]:
    """Expire overdue bookings, commit, then queue one expiry email each."""
    from app.infrastructure.mail import mail as mail_svc

    ids = await expire_overdue_payments(db, settings, booking_id=booking_id)
    if not ids:
        return ids
    await db.commit()
    for expired_id in ids:
        logger.info("Booking payment expired, cancelled.", extra={"booking_id": expired_id})
        await mail_svc.queue_booking_mail(
            db, booking_id=expired_id, kind="payment_expired", settings=settings
        )
    return ids
