"""Admin-only follow-up on a booking: who contacted the customer + a note."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking.booking_shared import BookingError, _utcnow
from app.infrastructure.persistence.models import Booking

_UNSET = object()


def _clean(value: str | None) -> str | None:
    return (value or "").replace("<", "").replace(">", "").strip() or None


async def update_staff_note(
    db: AsyncSession,
    booking_id: int,
    *,
    staff_note: str | None | object = _UNSET,
    contacted_by: str | None | object = _UNSET,
) -> Booking:
    """Change only what was passed; a new ``contacted_by`` restamps the time."""
    booking = (
        await db.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one_or_none()
    if booking is None:
        raise BookingError("Booking not found", status_code=404)

    now = _utcnow()
    if staff_note is not _UNSET:
        booking.staff_note = _clean(staff_note)  # type: ignore[arg-type]
    if contacted_by is not _UNSET:
        name = _clean(contacted_by)  # type: ignore[arg-type]
        if name is None:
            booking.contacted_by = None
            booking.contacted_at = None
        elif name != booking.contacted_by or booking.contacted_at is None:
            booking.contacted_by = name
            booking.contacted_at = now
    booking.updated_at = now

    await db.flush()
    await db.refresh(booking)
    return booking
