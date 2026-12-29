"""Trip search / details / seats — ports TripService public reads."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking.booking_tickets import sold_seats
from app.application.booking.payment_expiry import (
    has_departed,
    online_booking_closed,
)
from app.application.booking.pricing import calculate_breakdown
from app.application.booking.seats import available_seats
from app.application.booking.trip_blocks import block_map
from app.core.config import get_settings
from app.infrastructure.persistence.models import (
    Bus,
    Province,
    Route,
    RouteStop,
    Stop,
    Trip,
    bus_bus_service,
)
from app.infrastructure.persistence.models.fleet import BusService


async def _booked_map(
    db: AsyncSession, trip_ids: list[int], travel_date: date
) -> dict[int, int]:
    if not trip_ids:
        return {}
    sold = sold_seats()
    result = await db.execute(
        select(sold.c.trip_id, func.sum(sold.c.quantity))
        .where(sold.c.trip_id.in_(trip_ids), sold.c.booking_date == travel_date)
        .group_by(sold.c.trip_id)
    )
    return {int(tid): int(qty) for tid, qty in result.all()}


async def _bus_services_map(
    db: AsyncSession, bus_ids: list[int]
) -> dict[int, list[str]]:
    if not bus_ids:
        return {}
    result = await db.execute(
        select(bus_bus_service.c.bus_id, BusService.name)
        .join(BusService, BusService.id == bus_bus_service.c.bus_service_id)
        .where(bus_bus_service.c.bus_id.in_(bus_ids))
        .order_by(BusService.priority.desc())
    )
    out: dict[int, list[str]] = {}
    for bus_id, name in result.all():
        out.setdefault(int(bus_id), []).append(name)
    return out


async def search_trips(
    db: AsyncSession,
    *,
    origin_province_id: int,
    destination_province_id: int,
    travel_date: date,
) -> list[dict[str, Any]]:
    result = await db.execute(
        select(Trip, Route, Bus)
        .join(Route, Trip.route_id == Route.id)
        .join(Bus, Trip.bus_id == Bus.id)
        .where(
            Route.province_start_id == origin_province_id,
            Route.province_end_id == destination_province_id,
            Trip.is_active.is_(True),
        )
        .order_by(Trip.priority.desc(), Trip.start_time.asc())
    )
    rows = list(result.all())
    trip_ids = [t.id for t, _, _ in rows]
    bus_ids = [b.id for _, _, b in rows]
    booked = await _booked_map(db, trip_ids, travel_date)
    blocks = await block_map(db, trip_ids, travel_date)
    services = await _bus_services_map(db, bus_ids)

    items: list[dict[str, Any]] = []
    for trip, route, bus in rows:
        block = blocks.get(trip.id)
        seats = available_seats(
            seat_count=bus.seat_count,
            booked_quantity=booked.get(trip.id, 0),
            block_type=block.block_type if block else None,
        )
        breakdown = await calculate_breakdown(
            db,
            route_id=route.id,
            trip_id=trip.id,
            base_unit_price=int(trip.price or 0),
            travel_date=travel_date,
        )
        items.append(
            {
                "trip_id": trip.id,
                "route_id": route.id,
                "bus_id": bus.id,
                "start_time": trip.start_time,
                "end_time": trip.end_time,
                "price": int(trip.price or 0),
                "priority": trip.priority,
                "route_name": route.name,
                "route_slug": route.slug,
                "duration": route.duration,
                "distance_km": route.distance_km,
                "available_hotel_pickup": route.available_hotel_pickup,
                "bus_name": bus.name,
                "bus_model": bus.model_name,
                "seat_count": bus.seat_count,
                "available_seats": seats,
                "is_blocked": block is not None
                and block.block_type in ("sold_out", "off_day"),
                "is_departed": has_departed(
                    travel_date, trip.start_time, get_settings()
                ),
                "is_booking_closed": online_booking_closed(
                    travel_date, trip.start_time, get_settings()
                ),
                "block_type": block.block_type if block else None,
                "bus_services": services.get(bus.id, []),
                "effective_price": breakdown["final_unit_price"],
                "has_surcharge": breakdown["has_surcharge"],
                "bus_images": bus.image_list_url,
                "thumbnail_url": bus.thumbnail_url,
            }
        )
    return items


async def get_trip_details(
    db: AsyncSession,
    trip_id: int,
    travel_date: date,
) -> dict[str, Any] | None:
    result = await db.execute(
        select(Trip, Route, Bus)
        .join(Route, Trip.route_id == Route.id)
        .join(Bus, Trip.bus_id == Bus.id)
        .where(Trip.id == trip_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    trip, route, bus = row

    start_p = await db.get(Province, route.province_start_id)
    end_p = await db.get(Province, route.province_end_id)

    blocks = await block_map(db, [trip.id], travel_date)
    block = blocks.get(trip.id)
    booked = await _booked_map(db, [trip.id], travel_date)
    services = await _bus_services_map(db, [bus.id])
    seats = available_seats(
        seat_count=bus.seat_count,
        booked_quantity=booked.get(trip.id, 0),
        block_type=block.block_type if block else None,
    )
    breakdown = await calculate_breakdown(
        db,
        route_id=route.id,
        trip_id=trip.id,
        base_unit_price=int(trip.price or 0),
        travel_date=travel_date,
    )

    stops_result = await db.execute(
        select(RouteStop, Stop)
        .join(Stop, RouteStop.stop_id == Stop.id)
        .where(RouteStop.route_id == route.id)
        .order_by(RouteStop.priority.desc())
    )
    stops = [
        {
            "route_stop_id": rs.id,
            "stop_id": stop.id,
            "name": stop.name,
            "address": stop.address,
            "map_url": stop.map_url,
            "latitude": stop.latitude,
            "longitude": stop.longitude,
            "stop_type": rs.stop_type,
            "priority": rs.priority,
        }
        for rs, stop in stops_result.all()
    ]

    return {
        "trip_id": trip.id,
        "route_id": route.id,
        "bus_id": bus.id,
        "start_time": trip.start_time,
        "end_time": trip.end_time,
        "price": int(trip.price or 0),
        "priority": trip.priority,
        "route_name": route.name,
        "route_slug": route.slug,
        "duration": route.duration,
        "distance_km": route.distance_km,
        "available_hotel_pickup": route.available_hotel_pickup,
        "bus_name": bus.name,
        "bus_model": bus.model_name,
        "seat_count": bus.seat_count,
        "available_seats": seats,
        "is_blocked": block is not None and block.block_type in ("sold_out", "off_day"),
        "is_departed": has_departed(travel_date, trip.start_time, get_settings()),
        "is_booking_closed": online_booking_closed(
            travel_date, trip.start_time, get_settings()
        ),
        "block_type": block.block_type if block else None,
        "bus_services": services.get(bus.id, []),
        "effective_price": breakdown["final_unit_price"],
        "has_surcharge": breakdown["has_surcharge"],
        "start_province_name": start_p.name if start_p else None,
        "end_province_name": end_p.name if end_p else None,
        "bus_content": bus.content,
        "bus_images": bus.image_list_url,
        "thumbnail_url": bus.thumbnail_url,
        "is_off_day": bool(block and block.block_type == "off_day"),
        "block_note": block.note if block else None,
        "price_breakdown": breakdown,
        "stops": stops,
    }
