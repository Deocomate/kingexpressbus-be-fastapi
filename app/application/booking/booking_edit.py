"""Admin booking field edits (customer/stops/tickets/notes — not status)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking.booking_creation import validate_stop_selections
from app.application.booking.booking_shared import BookingError, _utcnow
from app.application.booking.booking_tickets import (
    build_extra_tickets,
    ensure_seats,
    set_totals,
    ticket_lines,
)
from app.application.booking.payment_expiry import assign_payment_deadline
from app.application.booking.pricing import resolve_effective_price
from app.core.config import get_settings
from app.infrastructure.persistence.models import Booking, Trip


async def _change_tickets(
    db: AsyncSession,
    booking: Booking,
    trip_id: int,
    booking_date: date,
    quantity: int,
    extras: dict[int, int],
    *,
    allow_blocked: bool,
) -> None:
    """Move the booking to these tickets and recompute its price.

    Types it already had on the same date keep the price the customer was
    given; new ones, and every type on a new date, get today's price.
    """
    same_date = booking_date == booking.booking_date
    old_quantity = dict(ticket_lines(booking)) if same_date else {}
    await ensure_seats(
        db,
        [
            (tid, count)
            for tid, count in ((trip_id, quantity), *extras.items())
            if count > old_quantity.get(tid, 0)
        ],
        booking_date,
        exclude_booking_id=booking.id,
        ignore_block=allow_blocked,
    )

    old_prices = {}
    if same_date:
        old_prices = {
            x.trip_id: (x.base_unit_price, x.surcharge_unit, x.final_unit_price)
            for x in booking.extra_tickets
        }
        old_prices[booking.trip_id] = (
            booking.base_unit_price,
            booking.global_surcharge_unit + booking.route_surcharge_unit,
            booking.final_unit_price,
        )

    if not same_date or extras != {x.trip_id: x.quantity for x in booking.extra_tickets}:
        new_extras = await build_extra_tickets(
            db, main_trip_id=trip_id, booking_date=booking_date, wanted=extras
        )
        for x in new_extras:
            if x.trip_id in old_prices:
                x.base_unit_price, x.surcharge_unit, x.final_unit_price = old_prices[x.trip_id]
        booking.extra_tickets = new_extras
    elif trip_id != booking.trip_id:
        # Same extras, other main type: still have to be cabins of one bus.
        await build_extra_tickets(
            db, main_trip_id=trip_id, booking_date=booking_date, wanted=extras
        )

    if not same_date or trip_id != booking.trip_id:
        old_start = await db.scalar(select(Trip.start_time).where(Trip.id == booking.trip_id))
        price = await resolve_effective_price(db, trip_id=trip_id, booking_date=booking_date)
        booking.surcharge_reason_snapshot = price.get("surcharge_reason_snapshot")
        booking.base_unit_price = int(price["base_unit_price"])
        booking.global_surcharge_unit = int(price["global_surcharge_unit"])
        booking.route_surcharge_unit = int(price["route_surcharge_unit"])
        booking.final_unit_price = int(price["final_unit_price"])
        if trip_id in old_prices:
            base, surcharge, final = old_prices[trip_id]
            booking.base_unit_price = base
            booking.global_surcharge_unit = 0
            booking.route_surcharge_unit = surcharge
            booking.final_unit_price = final
        booking.trip_id = trip_id
        booking.booking_date = booking_date
        new_start = await db.scalar(select(Trip.start_time).where(Trip.id == trip_id))
        if (
            booking.status == "confirmed"
            and booking.payment_method == "online_banking"
            and (not same_date or new_start != old_start)
        ):
            # The transfer deadline depends on the departure: a fresh one from
            # now, or moving to an earlier bus could cancel the booking at once.
            booking.confirmed_at = _utcnow()
            await assign_payment_deadline(db, booking, get_settings())

    booking.quantity = quantity
    set_totals(booking)


async def update_booking_fields(
    db: AsyncSession,
    booking_id: int,
    *,
    customer_name: str,
    customer_phone: str | None,
    customer_email: str | None,
    pickup_stop_id: int | None,
    dropoff_stop_id: int,
    quantity: int,
    notes_text: str | None,
    hotel_pickup_address: str | None = None,
    trip_id: int | None = None,
    booking_date: date | None = None,
    extra_tickets: dict[int, int] | None = None,
    allow_blocked: bool = False,
) -> Booking:
    """Admin edit — customer, stops, tickets and notes.

    ``trip_id`` (another bus type or time), ``booking_date`` and
    ``extra_tickets`` (trip id -> quantity) change only while nothing has been
    collected; None keeps them as they are. ``allow_blocked``: also onto a
    trip that is closed on this date, if it still has the seats.

    status/payment_status/confirmed_at/payment_transaction_id are deliberately
    excluded (see plan.md price-authority decision + phase-8 spec) — those
    move only through the confirm/cancel/complete/status action endpoints so
    the mail + confirmed_at + refund-note side effects always fire. Price is
    server-recomputed (see _change_tickets), never
    accepted from the client, matching the create-path price authority rule.

    pickup_stop_id=None means hotel pickup: `notes` is the sole storage for
    the pickup address (encoded via build_hotel_pickup_notes, read back via
    extract_hotel_pickup_address in mail.py) — never overwrite it with the
    raw free-text notes_text, or the address silently disappears from every
    booking confirmation/email that reads it afterward.
    """
    booking = (
        await db.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
    ).scalar_one_or_none()
    if booking is None:
        raise BookingError("Booking not found", status_code=404)
    if booking.status in ("cancelled", "completed"):
        raise BookingError("Cannot edit a completed or cancelled booking")
    if quantity < 1:
        raise BookingError("Quantity must be at least 1")
    if pickup_stop_id is None and not (hotel_pickup_address and hotel_pickup_address.strip()):
        raise BookingError("Hotel pickup address is required")

    trip_id = trip_id or booking.trip_id
    booking_date = booking_date or booking.booking_date
    current_extras = {x.trip_id: x.quantity for x in booking.extra_tickets}
    extras = current_extras if extra_tickets is None else extra_tickets
    tickets_changed = (trip_id, booking_date, extras) != (
        booking.trip_id,
        booking.booking_date,
        current_extras,
    )
    if tickets_changed and booking.payment_status == "paid":
        raise BookingError(
            "Vé đã thu tiền, không đổi được loại vé hay ngày đi. "
            "Chuyển về Chưa thu trước rồi sửa."
        )

    await validate_stop_selections(
        db,
        trip_id=trip_id,
        is_hotel_pickup=pickup_stop_id is None,
        pickup_stop_id=pickup_stop_id,
        dropoff_stop_id=dropoff_stop_id,
    )

    if tickets_changed or quantity != booking.quantity:
        await _change_tickets(
            db,
            booking,
            trip_id,
            booking_date,
            quantity,
            extras,
            allow_blocked=allow_blocked,
        )

    customer_notes = notes.strip_user_text(notes_text)
    if pickup_stop_id is None:
        booking.notes = notes.build_hotel_pickup_notes(
            hotel_address=hotel_pickup_address or "",
            customer_notes=customer_notes,
        )
    else:
        booking.notes = customer_notes

    booking.customer_name = customer_name.strip()
    booking.customer_phone = customer_phone.strip() if customer_phone else None
    booking.customer_email = customer_email.strip() if customer_email else None
    booking.dropoff_stop_id = dropoff_stop_id
    booking.pickup_stop_id = pickup_stop_id
    booking.updated_at = _utcnow()

    await db.flush()
    await db.refresh(booking)
    return booking
