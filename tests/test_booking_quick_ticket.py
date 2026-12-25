"""Quick ticket (issue_ticket): booked, confirmed and paid in one admin call."""

from __future__ import annotations

from datetime import time
from uuid import uuid4

import pytest_asyncio
from sqlalchemy import delete

from app.infrastructure.persistence.models import (
    Booking,
    Bus,
    District,
    DistrictType,
    Province,
    Route,
    RouteStop,
    Stop,
    Trip,
)
from app.infrastructure.persistence.session import AsyncSessionLocal
from app.presentation.api.v1.admin.bookings import bookings_write

URL = "/api/v1/admin/bookings"
MAP_URL = "https://maps.app.goo.gl/quick-test"


@pytest_asyncio.fixture
async def body():
    tag = uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        kind = DistrictType(name=f"T{tag}")
        a = Province(name="Quick A", slug=f"qa-{tag}")
        b = Province(name="Quick B", slug=f"qb-{tag}")
        bus = Bus(name="VIP 22 cabin double", model_name="Cabin", seat_count=5)
        db.add_all([kind, a, b, bus])
        await db.flush()
        d1 = District(province_id=a.id, district_type_id=kind.id, name="A1", slug=f"qa1-{tag}")
        d2 = District(province_id=b.id, district_type_id=kind.id, name="B1", slug=f"qb1-{tag}")
        route = Route(
            province_start_id=a.id, province_end_id=b.id, name="Quick A - Quick B",
            slug=f"quick-{tag}", price_default=300000, available_hotel_pickup=False,
        )
        db.add_all([d1, d2, route])
        await db.flush()
        up = Stop(district_id=d1.id, name="Office A", address="1 A St", map_url=MAP_URL)
        down = Stop(district_id=d2.id, name="Station B", address="2 B St")
        trip = Trip(
            bus_id=bus.id, route_id=route.id, start_time=time(21, 30), end_time=time(5, 0),
            price=300000,
        )
        db.add_all([up, down, trip])
        await db.flush()
        db.add_all([
            RouteStop(route_id=route.id, stop_id=up.id, stop_type="pickup"),
            RouteStop(route_id=route.id, stop_id=down.id, stop_type="dropoff"),
        ])
        await db.commit()
    yield {
        "trip_id": trip.id,
        "booking_date": "2031-03-04",
        "quantity": 2,
        "customer_name": "Ann Lee",
        "customer_phone": "+84912345678",
        "pickup_stop_id": up.id,
        "dropoff_stop_id": down.id,
        "total_price": 600000,
        "payment_method": "cash_on_pickup",
        "issue_ticket": True,
    }
    async with AsyncSessionLocal() as db:
        for model, clause in (
            (Booking, Booking.trip_id == trip.id),
            (Trip, Trip.id == trip.id),
            (RouteStop, RouteStop.route_id == route.id),
            (Route, Route.id == route.id),
            (Stop, Stop.id.in_([up.id, down.id])),
            (District, District.id.in_([d1.id, d2.id])),
            (Province, Province.id.in_([a.id, b.id])),
            (DistrictType, DistrictType.id == kind.id),
            (Bus, Bus.id == bus.id),
        ):
            await db.execute(delete(model).where(clause))
        await db.commit()


async def test_quick_ticket_is_confirmed_paid_and_printable(
    admin_client, body, monkeypatch
) -> None:
    mails = []

    async def _mail(*args):
        mails.append(args)

    monkeypatch.setattr(bookings_write, "bg_mail", _mail)
    payment = {"payment_status": "paid", "paid_amount": 550000, "paid_via": "bank_transfer"}
    r = await admin_client.post(URL, json={**body, "payment": payment})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["status"], out["payment_status"]) == ("confirmed", "paid")
    assert (out["paid_amount"], out["paid_via"]) == (550000, "bank_transfer")
    # Everything the ticket prints comes back with the create call.
    assert out["trip_start_time"] == "21:30:00"
    assert (out["route_from"], out["route_to"]) == ("Quick A", "Quick B")
    assert (out["pickup_stop_name"], out["dropoff_stop_name"]) == ("Office A", "Station B")
    assert out["pickup_map_url"] == MAP_URL
    assert mails == []


async def test_quick_ticket_unpaid_and_never_overbooks(admin_client, body) -> None:
    r = await admin_client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert (r.json()["status"], r.json()["payment_status"]) == ("confirmed", "unpaid")
    full = await admin_client.post(URL, json={**body, "quantity": 4, "total_price": 1200000})
    assert full.status_code == 422, full.text


async def test_payment_needs_issue_ticket(admin_client, body) -> None:
    r = await admin_client.post(
        URL, json={**body, "issue_ticket": False, "payment": {"payment_status": "paid"}}
    )
    assert r.status_code == 422, r.text


async def test_trip_picker_tells_same_time_trips_apart(admin_client, body) -> None:
    async with AsyncSessionLocal() as db:
        trip = await db.get(Trip, body["trip_id"])
        db.add(Trip(
            bus_id=trip.bus_id, route_id=trip.route_id, start_time=trip.start_time,
            end_time=trip.end_time, price=1, is_active=False,
        ))
        await db.commit()
        route_id = trip.route_id
    try:
        r = await admin_client.get(
            "/api/v1/admin/options/trips", params={"q": "Quick A", "route_id": route_id}
        )
        assert r.json()["results"] == [{
            "id": body["trip_id"],
            "text": "21:30 · VIP 22 cabin double · 300.000đ · Quick A - Quick B",
        }]
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(Trip).where(Trip.route_id == route_id, Trip.id != body["trip_id"])
            )
            await db.commit()
