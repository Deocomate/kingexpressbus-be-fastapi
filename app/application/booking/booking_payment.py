"""Admin-recorded payment collection (cash at the office, discounts, extra charges)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking.booking_shared import BookingError, _utcnow
from app.infrastructure.persistence.models import Booking


def _default_paid_via(booking: Booking) -> str:
    return "bank_transfer" if booking.payment_method == "online_banking" else "cash"


def paid_mail_blocker(booking: Booking) -> str | None:
    """Why the "payment received, seat reserved" email can't go out; None if it can."""
    if booking.payment_status != "paid":
        return "Vé chưa được ghi nhận đã thu tiền."
    if booking.status != "confirmed":
        return "Chỉ gửi được khi vé ở trạng thái Đã xác nhận."
    if not booking.customer_email:
        return "Khách không có email."
    return None


async def update_booking_payment(
    db: AsyncSession,
    booking_id: int,
    *,
    payment_status: str,
    paid_amount: int | None = None,
    paid_via: str | None = None,
    payment_note: str | None = None,
) -> Booking:
    """Mark a booking paid/unpaid and record what was actually collected.

    Marking unpaid clears the collection record. ``payment_method`` (what the
    customer chose) is left untouched; ``paid_via`` records what really
    happened, e.g. a QR booking paid in cash at the office.
    """
    booking = (
        await db.execute(
            select(Booking).where(Booking.id == booking_id).with_for_update()
        )
    ).scalar_one_or_none()
    if booking is None:
        raise BookingError("Booking not found", status_code=404)

    note = (payment_note or "").replace("<", "").replace(">", "").strip() or None
    now = _utcnow()
    if payment_status == "paid":
        # May be below total_price (discount) or above it (customer upgraded
        # on the spot, e.g. 1 double cabin -> 2 single cabins).
        amount = int(booking.total_price) if paid_amount is None else paid_amount
        if booking.payment_status != "paid" or booking.paid_at is None:
            booking.paid_at = now
        booking.payment_status = "paid"
        booking.paid_amount = amount
        booking.paid_via = paid_via or booking.paid_via or _default_paid_via(booking)
        booking.payment_note = note
    else:
        booking.payment_status = "unpaid"
        booking.paid_amount = None
        booking.paid_via = None
        booking.paid_at = None
        booking.payment_note = note
    booking.updated_at = now

    await db.flush()
    await db.refresh(booking)
    return booking
