"""Booking lookups + admin list/count/filter helpers."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.application.booking.booking_shared import ALL_STATUSES
from app.infrastructure.persistence.models import Booking, Bus, Province, Route, Stop, Trip


async def get_booking_by_code(db: AsyncSession, code: str) -> Booking | None:
    result = await db.execute(select(Booking).where(Booking.booking_code == code))
    return result.scalar_one_or_none()


async def get_booking_by_id(db: AsyncSession, booking_id: int) -> Booking | None:
    return await db.get(Booking, booking_id)


async def list_bookings_for_user(db: AsyncSession, user_id: int) -> list[Booking]:
    result = await db.execute(
        select(Booking)
        .where(Booking.user_id == user_id)
        .order_by(Booking.booking_date.desc(), Booking.id.desc())
    )
    return list(result.scalars().all())


def _apply_trip_filters(
    stmt,
    *,
    route_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
):
    """Route (via the booking's trip) and departure-date range filters."""
    if route_id is not None:
        stmt = stmt.where(
            Booking.trip_id.in_(select(Trip.id).where(Trip.route_id == route_id))
        )
    if date_from is not None:
        stmt = stmt.where(Booking.booking_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Booking.booking_date <= date_to)
    return stmt


async def list_bookings_admin(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 25,
    status_filter: str | None = None,
    q: str | None = None,
    upcoming: bool = False,
    route_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[list[Booking], int]:
    page = max(1, page)
    page_size = min(max(1, page_size), 100)
    stmt = select(Booking)
    if upcoming:
        # Upcoming filter:
        # pending/confirmed bookings ordered by departure (date, then trip
        # start time). status/q filters are ignored in this mode, same as
        # the admin dashboard upcoming list.
        stmt = (
            stmt.join(Trip, Booking.trip_id == Trip.id)
            .where(Booking.status.in_(("pending", "confirmed")))
            .where(Booking.booking_date >= date.today())
            .order_by(Booking.booking_date.asc(), Trip.start_time.asc())
        )
    else:
        if status_filter and status_filter in ALL_STATUSES:
            stmt = stmt.where(Booking.status == status_filter)
        stmt = _apply_trip_filters(
            stmt, route_id=route_id, date_from=date_from, date_to=date_to
        )
        if q:
            like = f"%{q}%"
            route_trips = (
                select(Trip.id)
                .join(Route, Trip.route_id == Route.id)
                .where(Route.name.like(like))
            )
            stmt = stmt.where(
                (Booking.booking_code.like(like))
                | (Booking.customer_name.like(like))
                | (Booking.customer_phone.like(like))
                | (Booking.trip_id.in_(route_trips))
            )
        if date_from is not None or date_to is not None:
            # Filtering by departure date = working a trip manifest:
            # order by departure (date, then trip start time).
            stmt = stmt.join(Trip, Booking.trip_id == Trip.id).order_by(
                Booking.booking_date.asc(), Trip.start_time.asc(), Booking.id.asc()
            )
        else:
            # Newest booking requests first (created_at), not departure date.
            stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.desc())
    total = int(
        await db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    )
    result = await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    return list(result.scalars().all()), total


async def attach_trip_details(db: AsyncSession, bookings: list[Booking]) -> None:
    """Expose departure time, route (from → to), bus and stop names for admin output."""
    trip_ids = {b.trip_id for b in bookings}
    if not trip_ids:
        return
    start = aliased(Province)
    end = aliased(Province)
    rows = (
        await db.execute(
            select(
                Trip.id,
                Trip.start_time,
                Route.name,
                start.name,
                end.name,
                Bus.name,
            )
            .join(Route, Trip.route_id == Route.id)
            .outerjoin(start, Route.province_start_id == start.id)
            .outerjoin(end, Route.province_end_id == end.id)
            .outerjoin(Bus, Trip.bus_id == Bus.id)
            .where(Trip.id.in_(trip_ids))
        )
    ).all()
    trips = {row[0]: row[1:] for row in rows}

    stop_ids = {
        sid
        for b in bookings
        for sid in (b.pickup_stop_id, b.dropoff_stop_id)
        if sid is not None
    }
    stop_names: dict[int, str] = {}
    if stop_ids:
        stop_names = dict(
            (await db.execute(select(Stop.id, Stop.name).where(Stop.id.in_(stop_ids)))).all()
        )

    for booking in bookings:
        start_time, route_name, from_name, to_name, bus_name = trips.get(
            booking.trip_id, (None, None, None, None, None)
        )
        booking.trip_start_time = start_time
        booking.route_name = route_name
        booking.route_from = from_name
        booking.route_to = to_name
        booking.bus_name = bus_name
        booking.pickup_stop_name = stop_names.get(booking.pickup_stop_id)
        booking.dropoff_stop_name = stop_names.get(booking.dropoff_stop_id)


async def count_bookings_by_status(
    db: AsyncSession,
    *,
    route_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, int]:
    stmt = _apply_trip_filters(
        select(Booking.status, func.count()),
        route_id=route_id,
        date_from=date_from,
        date_to=date_to,
    ).group_by(Booking.status)
    rows = (await db.execute(stmt)).all()
    counts = {status_val: 0 for status_val in ALL_STATUSES}
    for status_val, count in rows:
        counts[str(status_val)] = int(count)
    counts["all"] = sum(counts.values())
    return counts
