"""Bank-transfer payment deadline, reminder and auto-cancel.

The deadline is fixed when the admin confirms the booking (the payment
request email with the QR goes out then): 6 hours, or 2 hours when the trip
leaves within 24 hours. Confirmed outside 9:00-17:00 local time, the customer
is likely asleep, so the deadline is the next noon instead. Always capped at
1 hour before departure and never shorter than 30 minutes. Shortly before it, the customer gets one ``payment_reminder``
email; unpaid bookings past it are cancelled, which frees the seats, and the
customer gets a ``payment_expired`` email.

Cash-at-office bookings have no deadline: the customer pays when boarding,
so cancelling them would only lose real passengers.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking.booking_shared import _utcnow
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking, Trip

logger = logging.getLogger(__name__)

# Reminders go out once a quarter of the window is left, 15-60 minutes before
# the deadline; windows shorter than this get no reminder (the payment request
# email is still fresh).
_REMINDER_MIN_LEAD = timedelta(minutes=15)
_REMINDER_MAX_LEAD = timedelta(minutes=60)
_REMINDER_MIN_WINDOW = timedelta(minutes=45)


def _app_tz(settings: Settings) -> tzinfo:
    try:
        return ZoneInfo(settings.app_timezone)
    except Exception:
        # No tz database (e.g. Windows without tzdata). Vietnam has no DST.
        return (
            timezone(timedelta(hours=7))
            if settings.app_timezone in ("Asia/Ho_Chi_Minh", "Asia/Saigon")
            else timezone.utc
        )


def departure_utc(booking_date: date, start_time: time, settings: Settings) -> datetime:
    """Naive-UTC departure of a trip on ``booking_date`` (local app timezone)."""
    local = datetime.combine(booking_date, start_time).replace(tzinfo=_app_tz(settings))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def has_departed(booking_date: date, start_time: time, settings: Settings) -> bool:
    """Whether the trip on ``booking_date`` has already left (local app timezone)."""
    return departure_utc(booking_date, start_time, settings) <= _utcnow()


def online_booking_closed(
    booking_date: date, start_time: time, settings: Settings
) -> bool:
    """Whether customers can no longer book the trip online: about to leave or gone."""
    cutoff = timedelta(minutes=settings.online_booking_cutoff_minutes)
    return departure_utc(booking_date, start_time, settings) - cutoff <= _utcnow()


def _off_hours_deadline(confirmed_at: datetime, settings: Settings) -> datetime | None:
    """Next local noon (naive UTC) when confirmed outside working hours, else None.

    17:00-24:00 gives noon of the next day; 0:00-9:00 gives noon of that same day.
    """
    local = confirmed_at.replace(tzinfo=timezone.utc).astimezone(_app_tz(settings))
    if settings.payment_day_start_hour <= local.hour < settings.payment_day_end_hour:
        return None
    day = local.date()
    if local.hour >= settings.payment_day_end_hour:
        day += timedelta(days=1)
    return departure_utc(day, time(settings.payment_off_hours_deadline_hour), settings)


def compute_payment_deadline(
    confirmed_at: datetime, departure: datetime | None, settings: Settings
) -> datetime:
    """Naive-UTC deadline for a booking confirmed at ``confirmed_at``."""
    deadline = _off_hours_deadline(confirmed_at, settings)
    if deadline is None:
        near = departure is not None and departure - confirmed_at < timedelta(
            hours=settings.payment_near_departure_hours
        )
        hours = (
            settings.payment_window_hours_near if near else settings.payment_window_hours
        )
        deadline = confirmed_at + timedelta(hours=hours)
    if departure is not None:
        cutoff = departure - timedelta(
            minutes=settings.payment_cutoff_before_departure_minutes
        )
        deadline = min(deadline, cutoff)
    return max(
        deadline, confirmed_at + timedelta(minutes=settings.payment_min_window_minutes)
    )


async def assign_payment_deadline(
    db: AsyncSession, booking: Booking, settings: Settings
) -> None:
    """Fix the deadline of a just-confirmed bank-transfer booking."""
    if booking.payment_method != "online_banking" or booking.confirmed_at is None:
        booking.payment_deadline_at = None
        return
    start_time = await db.scalar(select(Trip.start_time).where(Trip.id == booking.trip_id))
    departure = (
        departure_utc(booking.booking_date, start_time, settings)
        if isinstance(start_time, time) and isinstance(booking.booking_date, date)
        else None
    )
    booking.payment_deadline_at = compute_payment_deadline(
        booking.confirmed_at, departure, settings
    )
    booking.payment_reminder_sent_at = None


def payment_deadline(booking: Booking, settings: Settings) -> datetime | None:
    """Naive-UTC deadline while the booking is awaiting a bank transfer."""
    if (
        booking.payment_method != "online_banking"
        or booking.status != "confirmed"
        or booking.payment_status == "paid"
        or booking.confirmed_at is None
    ):
        return None
    stored = getattr(booking, "payment_deadline_at", None)
    if stored is not None:
        return stored
    return booking.confirmed_at + timedelta(minutes=settings.sepay_payment_timeout_minutes)


def payment_window(booking: Booking, settings: Settings) -> timedelta | None:
    """Time the customer was given to pay (deadline - confirmation).

    Unlike ``payment_deadline`` this also answers for paid/cancelled bookings,
    so the expiry email can say how long the customer had.
    """
    if booking.payment_method != "online_banking" or booking.confirmed_at is None:
        return None
    deadline = getattr(booking, "payment_deadline_at", None) or (
        booking.confirmed_at + timedelta(minutes=settings.sepay_payment_timeout_minutes)
    )
    return deadline - booking.confirmed_at


def reminder_lead(window: timedelta) -> timedelta | None:
    """How long before the deadline the reminder goes out (None: no reminder)."""
    if window < _REMINDER_MIN_WINDOW:
        return None
    return min(max(window / 4, _REMINDER_MIN_LEAD), _REMINDER_MAX_LEAD)


def format_duration(value: timedelta, lang: str = "vi") -> str:
    """'6 giờ' / '1 giờ 30 phút' / '45 phút' (or English)."""
    minutes = max(int(round(value.total_seconds() / 60)), 0)
    hours, rest = divmod(minutes, 60)
    if lang == "en":
        parts = []
        if hours:
            parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
        if rest or not hours:
            parts.append(f"{rest} minute{'s' if rest != 1 else ''}")
        return " ".join(parts)
    parts = []
    if hours:
        parts.append(f"{hours} giờ")
    if rest or not hours:
        parts.append(f"{rest} phút")
    return " ".join(parts)


def as_utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value is not None else None


def is_overdue(booking: Booking, settings: Settings, now: datetime | None = None) -> bool:
    deadline = payment_deadline(booking, settings)
    return deadline is not None and (now or _utcnow()) >= deadline


def is_payment_expired(booking: Booking) -> bool:
    """True when the booking is cancelled because the deadline passed.

    A booking restored afterwards keeps the note but is no longer expired.
    """
    return booking.status == "cancelled" and notes.notes_contain(
        booking.notes, notes.NOTE_PAYMENT_EXPIRED_PREFIX
    )


def attach_payment_state(bookings: Iterable[Booking], settings: Settings) -> None:
    """Expose ``payment_expires_at`` / ``payment_expired`` for admin output."""
    for booking in bookings:
        booking.payment_expires_at = as_utc(payment_deadline(booking, settings))
        booking.payment_expired = is_payment_expired(booking)


def _awaiting_transfer():
    return (
        Booking.payment_method == "online_banking",
        Booking.status == "confirmed",
        Booking.payment_status != "paid",
        Booking.confirmed_at.is_not(None),
    )


async def expire_overdue_payments(
    db: AsyncSession,
    settings: Settings,
    *,
    booking_id: int | None = None,
) -> list[int]:
    """Cancel unpaid online bookings past the deadline; return their ids (flushed)."""
    now = _utcnow()
    legacy_cutoff = now - timedelta(minutes=settings.sepay_payment_timeout_minutes)
    stmt = select(Booking).where(
        *_awaiting_transfer(),
        or_(
            Booking.payment_deadline_at <= now,
            and_(
                Booking.payment_deadline_at.is_(None),
                Booking.confirmed_at <= legacy_cutoff,
            ),
        ),
    )
    if booking_id is not None:
        stmt = stmt.where(Booking.id == booking_id)
    rows = (await db.execute(stmt.with_for_update(skip_locked=True))).scalars().all()
    for booking in rows:
        window = payment_window(booking, settings)
        booking.status = "cancelled"
        booking.updated_at = now
        booking.notes = notes.append_note(
            booking.notes,
            f"{notes.NOTE_PAYMENT_EXPIRED_PREFIX}Quá hạn thanh toán"
            + (f" ({format_duration(window)})" if window is not None else "")
            + " chưa chuyển khoản — hệ thống tự động hủy vé",
        )
    if rows:
        await db.flush()
    return [int(b.id) for b in rows]


async def due_payment_reminders(db: AsyncSession, settings: Settings) -> list[int]:
    """Mark bookings whose reminder is due as reminded; return their ids (flushed)."""
    now = _utcnow()
    stmt = select(Booking).where(
        *_awaiting_transfer(),
        Booking.payment_reminder_sent_at.is_(None),
        Booking.customer_email.is_not(None),
        Booking.payment_deadline_at > now,
        Booking.payment_deadline_at <= now + _REMINDER_MAX_LEAD,
    )
    rows = (await db.execute(stmt.with_for_update(skip_locked=True))).scalars().all()
    due: list[Booking] = []
    for booking in rows:
        lead = reminder_lead(booking.payment_deadline_at - booking.confirmed_at)
        if lead is not None and booking.payment_deadline_at - now <= lead:
            booking.payment_reminder_sent_at = now
            due.append(booking)
    if due:
        await db.flush()
    return [int(b.id) for b in due]


async def run_payment_reminders(db: AsyncSession, settings: Settings) -> list[int]:
    """Send one "pay before HH:MM" email to each booking whose reminder is due."""
    from app.infrastructure.mail import mail as mail_svc

    ids = await due_payment_reminders(db, settings)
    if not ids:
        return ids
    await db.commit()
    for booking_id in ids:
        logger.info("Payment reminder queued.", extra={"booking_id": booking_id})
        await mail_svc.queue_booking_mail(
            db, booking_id=booking_id, kind="payment_reminder", settings=settings
        )
    return ids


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
