"""Ticket types of a booking: the main trip plus extra tickets of other types.

Also the one place that counts sold seats, so no caller can forget the extras.
"""

from __future__ import annotations

import re
from datetime import date, time

from sqlalchemy import Subquery, func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking.booking_shared import COUNTED_STATUSES, BookingError
from app.application.booking.pricing import resolve_effective_price
from app.application.booking.seats import available_seats
from app.application.booking.trip_blocks import block_type_on
from app.infrastructure.persistence.models import (
    Booking,
    BookingExtraTicket,
    Bus,
    Trip,
)

# Trips of one real bus are sometimes entered a few minutes apart.
SAME_BUS_MINUTES = 5


def sold_seats() -> Subquery:
    """(trip_id, booking_date, quantity) of every ticket that holds seats."""
    main = select(Booking.trip_id, Booking.booking_date, Booking.quantity).where(
        Booking.status.in_(COUNTED_STATUSES)
    )
    extra = (
        select(BookingExtraTicket.trip_id, Booking.booking_date, BookingExtraTicket.quantity)
        .join(Booking, BookingExtraTicket.booking_id == Booking.id)
        .where(Booking.status.in_(COUNTED_STATUSES))
    )
    return union_all(main, extra).subquery("sold_seats")


def ticket_lines(booking: Booking) -> list[tuple[int, int]]:
    """(trip id, quantity) of each ticket type, main type first."""
    return [
        (booking.trip_id, booking.quantity),
        *((e.trip_id, e.quantity) for e in booking.extra_tickets),
    ]


async def seats_left(
    db: AsyncSession,
    trip_id: int,
    booking_date: date,
    *,
    exclude_booking_id: int | None = None,
    ignore_block: bool = False,
) -> int:
    """Free seats now, with the trip locked until the transaction ends.

    ``ignore_block``: count seats as if the trip was not closed for sale.

    Locking reads (not ``sold_seats``): they see what another transaction
    committed while this one waited for the trip.
    """
    trip_row = (
        await db.execute(
            select(Bus.seat_count, Trip.is_active)
            .select_from(Trip)
            .join(Bus, Trip.bus_id == Bus.id)
            .where(Trip.id == trip_id)
            .with_for_update()
        )
    ).one_or_none()
    if trip_row is None or not trip_row.is_active:
        raise BookingError("Chuyến xe không còn hoạt động")
    block_type = None if ignore_block else await block_type_on(db, trip_id, booking_date)
    booked = 0
    for stmt in (
        select(func.coalesce(func.sum(Booking.quantity), 0)).where(
            Booking.trip_id == trip_id
        ),
        select(func.coalesce(func.sum(BookingExtraTicket.quantity), 0))
        .join(Booking, BookingExtraTicket.booking_id == Booking.id)
        .where(BookingExtraTicket.trip_id == trip_id),
    ):
        stmt = stmt.where(
            Booking.booking_date == booking_date, Booking.status.in_(COUNTED_STATUSES)
        )
        if exclude_booking_id is not None:
            stmt = stmt.where(Booking.id != exclude_booking_id)
        booked += int(await db.scalar(stmt.with_for_update()) or 0)
    return available_seats(
        seat_count=int(trip_row.seat_count),
        booked_quantity=booked,
        block_type=block_type,
    )


async def ensure_seats(
    db: AsyncSession,
    lines: list[tuple[int, int]],
    booking_date: date,
    *,
    exclude_booking_id: int | None = None,
    ignore_block: bool = False,
) -> None:
    """Every line must fit. Staff only: the message tells how many seats are left."""
    # In id order, so two bookings of the same trips cannot deadlock.
    for trip_id, quantity in sorted(lines):
        left = await seats_left(
            db,
            trip_id,
            booking_date,
            exclude_booking_id=exclude_booking_id,
            ignore_block=ignore_block,
        )
        if quantity > left:
            raise BookingError(
                f"Không đủ chỗ: vé cần {quantity} chỗ, chuyến chỉ còn {left}"
            )


def _is_cabin(bus: Bus) -> bool:
    return bool(re.search("cabin", f"{bus.name} {bus.model_name or ''}", re.IGNORECASE))


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


async def build_extra_tickets(
    db: AsyncSession,
    *,
    main_trip_id: int,
    booking_date: date,
    wanted: dict[int, int],
) -> list[BookingExtraTicket]:
    """Priced extra tickets. Only cabins that leave together can be mixed."""
    if not wanted:
        return []
    if main_trip_id in wanted:
        raise BookingError("Loại vé kèm phải khác loại vé chính")
    rows = await db.execute(
        select(Trip, Bus)
        .join(Bus, Trip.bus_id == Bus.id)
        .where(Trip.id.in_([main_trip_id, *wanted]))
    )
    trips = {trip.id: (trip, bus) for trip, bus in rows}
    if main_trip_id not in trips:
        raise BookingError("Trip not found or inactive")
    main, main_bus = trips[main_trip_id]
    out = []
    for trip_id, quantity in wanted.items():
        trip, bus = trips.get(trip_id, (None, None))
        if trip is None or not trip.is_active:
            raise BookingError("Trip not found or inactive")
        if (
            trip.route_id != main.route_id
            or abs(_minutes(trip.start_time) - _minutes(main.start_time)) > SAME_BUS_MINUTES
            or not (_is_cabin(bus) and _is_cabin(main_bus))
        ):
            raise BookingError("Chỉ đặt lẫn được cabin đơn và cabin đôi cùng tuyến, cùng giờ")
        price = await resolve_effective_price(db, trip_id=trip_id, booking_date=booking_date)
        out.append(
            BookingExtraTicket(
                trip_id=trip_id,
                quantity=quantity,
                base_unit_price=int(price["base_unit_price"]),
                surcharge_unit=int(price["total_surcharge_unit"]),
                final_unit_price=int(price["final_unit_price"]),
                bus_name=bus.name,
                bus_model_name=bus.model_name,
            )
        )
    return out


def set_totals(booking: Booking) -> None:
    """Totals from the unit prices stored on the booking and its extra tickets."""
    booking.total_surcharge_amount = (
        booking.global_surcharge_unit + booking.route_surcharge_unit
    ) * booking.quantity + sum(e.surcharge_unit * e.quantity for e in booking.extra_tickets)
    booking.total_price = booking.final_unit_price * booking.quantity + sum(
        e.final_unit_price * e.quantity for e in booking.extra_tickets
    )
