"""Booking trash: admins delete (e.g. duplicate) bookings and can restore them.

Deleting is soft: the row stays, ``deleted_at`` hides it from every list and
the status becomes ``cancelled`` so seat counts, revenue and payment sweeps
ignore it without each query knowing about the trash. No email is sent.
Restoring returns the booking to the status it had, if the seats are still
free and the trip has not left.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import payment_expiry
from app.application.booking.booking_restore import _seats_left
from app.application.booking.booking_shared import (
    COUNTED_STATUSES,
    BookingError,
    _utcnow,
)
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking, Trip


async def trash_bookings(
    db: AsyncSession, ids: list[int], *, deleted_by: str | None
) -> int:
    """Move the given bookings to the trash; return how many were moved."""
    rows = (
        await db.execute(
            select(Booking)
            .where(Booking.id.in_(ids), Booking.deleted_at.is_(None))
            .with_for_update()
        )
    ).scalars().all()
    now = _utcnow()
    who = (deleted_by or "").replace("<", "").replace(">", "").strip()[:64] or None
    for booking in rows:
        booking.deleted_from_status = booking.status
        booking.status = "cancelled"
        booking.deleted_at = now
        booking.deleted_by = who
        booking.updated_at = now
    if rows:
        await db.flush()
    return len(rows)


async def untrash_booking(
    db: AsyncSession, booking_id: int, *, settings: Settings
) -> Booking:
    booking = (
        await db.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one_or_none()
    if booking is None:
        raise BookingError("Booking not found", status_code=404)
    if booking.deleted_at is None:
        raise BookingError("Vé không nằm trong thùng rác")

    status = booking.deleted_from_status or "cancelled"
    now = _utcnow()
    if status in COUNTED_STATUSES:
        if status in ("pending", "confirmed"):
            start_time = await db.scalar(
                select(Trip.start_time).where(Trip.id == booking.trip_id)
            )
            if start_time is not None and payment_expiry.departure_utc(
                booking.booking_date, start_time, settings
            ) <= now:
                status = "cancelled"
        if status != "cancelled":
            left = await _seats_left(db, booking)
            if booking.quantity > left:
                raise BookingError(
                    f"Không đủ chỗ để khôi phục: vé cần {booking.quantity} chỗ, "
                    f"chuyến chỉ còn {left}"
                )

    booking.status = status
    booking.deleted_at = None
    booking.deleted_by = None
    booking.deleted_from_status = None
    booking.updated_at = now
    if (
        status == "confirmed"
        and booking.payment_method == "online_banking"
        and booking.payment_status != "paid"
    ):
        # The old transfer deadline has likely passed: give a fresh one.
        booking.confirmed_at = now
        await payment_expiry.assign_payment_deadline(db, booking, settings)

    await db.flush()
    await db.refresh(booking)
    return booking
