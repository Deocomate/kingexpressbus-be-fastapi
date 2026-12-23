"""Bring a cancelled booking back as "held" (confirmed, still unpaid).

Typical case: the bank-transfer deadline passed and the booking was
cancelled automatically, then the customer replied. The seat must still be
free and the trip not yet gone.

``mode``:
- ``transfer``: keep waiting for the bank transfer, with a fresh deadline
  (same rule as a new confirmation, counted from now) — the expiry sweep applies again.
- ``cash``: switch to pay at the office / on board — no deadline.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking import payment_expiry
from app.application.booking.booking_shared import (
    COUNTED_STATUSES,
    BookingError,
    BookingResult,
    EmailAction,
    _utcnow,
)
from app.application.booking.seats import available_seats
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking, Bus, Trip, TripBlock

RestoreMode = Literal["transfer", "cash"]

NOTE_RESTORED_PREFIX = "[RESTORED]: "


async def _seats_left(db: AsyncSession, booking: Booking) -> int:
    trip_row = (
        await db.execute(
            select(Bus.seat_count, Trip.is_active)
            .select_from(Trip)
            .join(Bus, Trip.bus_id == Bus.id)
            .where(Trip.id == booking.trip_id)
            .with_for_update()
        )
    ).one_or_none()
    if trip_row is None or not trip_row.is_active:
        raise BookingError("Chuyến xe không còn hoạt động")
    block_type = await db.scalar(
        select(TripBlock.block_type)
        .where(
            TripBlock.trip_id == booking.trip_id,
            TripBlock.start_date <= booking.booking_date,
            TripBlock.end_date >= booking.booking_date,
        )
        .limit(1)
    )
    booked = int(
        await db.scalar(
            select(func.coalesce(func.sum(Booking.quantity), 0)).where(
                Booking.trip_id == booking.trip_id,
                Booking.booking_date == booking.booking_date,
                Booking.status.in_(COUNTED_STATUSES),
                Booking.id != booking.id,
            )
        )
        or 0
    )
    return available_seats(
        seat_count=int(trip_row.seat_count),
        booked_quantity=booked,
        block_type=block_type,
    )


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

    left = await _seats_left(db, booking)
    if booking.quantity > left:
        raise BookingError(
            f"Không đủ chỗ: vé cần {booking.quantity} chỗ, chuyến chỉ còn {left}"
        )

    if mode == "cash":
        booking.payment_method = "cash_on_pickup"
    elif booking.payment_method != "online_banking":
        raise BookingError("Vé này không thanh toán bằng chuyển khoản")

    booking.status = "confirmed"
    booking.confirmed_at = now
    booking.updated_at = now
    await payment_expiry.assign_payment_deadline(db, booking, settings)
    booking.notes = notes.append_note(
        booking.notes,
        NOTE_RESTORED_PREFIX
        + (
            "Admin khôi phục vé — giữ chỗ, chờ chuyển khoản"
            if mode == "transfer"
            else "Admin khôi phục vé — giữ chỗ, thu tiền tại nhà xe"
        ),
    )

    email_action: EmailAction
    if booking.payment_status == "paid":
        email_action = "approval"
    elif booking.payment_method == "online_banking":
        email_action = "payment_request"
    else:
        email_action = "approval"

    await db.flush()
    await db.refresh(booking)
    return BookingResult(booking=booking, email_action=email_action)
