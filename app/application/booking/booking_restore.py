"""Bring a cancelled booking back as "held" (confirmed).

Typical case: the bank-transfer deadline passed and the booking was
cancelled automatically, then the customer replied. The seat must still be
free and the trip not yet gone.

``mode``:
- ``transfer``: keep waiting for the bank transfer, with a fresh deadline
  (same rule as a new confirmation, counted from now) — the expiry sweep applies again.
- ``cash``: switch to pay at the office / on board — no deadline.

A booking already marked paid ignores ``mode``: nothing is left to collect, and
``payment_method`` (what the customer chose) may differ from how they paid.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking import payment_expiry
from app.application.booking.booking_shared import (
    BookingError,
    BookingResult,
    EmailAction,
    _utcnow,
)
from app.application.booking.booking_tickets import ensure_seats, ticket_lines
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking, Trip

RestoreMode = Literal["transfer", "cash"]

NOTE_RESTORED_PREFIX = "[RESTORED]: "


async def restore_booking(
    db: AsyncSession,
    booking_id: int,
    *,
    mode: RestoreMode,
    settings: Settings,
) -> BookingResult:
    booking = (
        await db.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one_or_none()
    if booking is None:
        raise BookingError("Booking not found", status_code=404)
    if booking.status != "cancelled":
        raise BookingError("Chỉ khôi phục được vé đã hủy")
    if getattr(booking, "deleted_at", None) is not None:
        raise BookingError("Vé đang ở thùng rác — khôi phục từ thùng rác trước")

    now = _utcnow()
    start_time = await db.scalar(select(Trip.start_time).where(Trip.id == booking.trip_id))
    if start_time is not None:
        departure = payment_expiry.departure_utc(booking.booking_date, start_time, settings)
        if departure <= now:
            raise BookingError("Chuyến đã khởi hành, không thể khôi phục vé")

    await ensure_seats(
        db, ticket_lines(booking), booking.booking_date, exclude_booking_id=booking.id
    )

    paid = booking.payment_status == "paid"
    if paid:
        note = "đã thanh toán"
    elif mode == "cash":
        booking.payment_method = "cash_on_pickup"
        note = "thu tiền tại nhà xe"
    elif booking.payment_method != "online_banking":
        raise BookingError("Vé này không thanh toán bằng chuyển khoản")
    else:
        note = "chờ chuyển khoản"

    booking.status = "confirmed"
    booking.confirmed_at = now
    booking.updated_at = now
    await payment_expiry.assign_payment_deadline(db, booking, settings)
    booking.notes = notes.append_note(
        booking.notes,
        f"{NOTE_RESTORED_PREFIX}Admin khôi phục vé — giữ chỗ, {note}",
    )

    email_action: EmailAction
    if paid:
        email_action = "approval"
    elif booking.payment_method == "online_banking":
        email_action = "payment_request"
    else:
        email_action = "approval"

    await db.flush()
    await db.refresh(booking)
    return BookingResult(booking=booking, email_action=email_action)
