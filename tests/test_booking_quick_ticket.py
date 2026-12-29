"""Quick ticket (issue_ticket): booked, confirmed and paid in one admin call."""

from __future__ import annotations

from datetime import date, time
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.config import get_settings
from app.infrastructure.mail.mail import prepare_mail_details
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
    TripBlock,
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
    assert (out["trip_start_time"], out["pickup_time"]) == ("21:30:00", "21:00:00")
    assert (out["route_from"], out["route_to"]) == ("Quick A", "Quick B")
    assert (out["pickup_stop_name"], out["dropoff_stop_name"]) == ("Office A", "Station B")
    assert out["pickup_map_url"] == MAP_URL
    assert mails == []


async def test_ticket_qr_page_shows_the_trip_but_no_contact(admin_client, body) -> None:
    booked = (await admin_client.post(URL, json=body)).json()
    url = f"/api/v1/bookings/ticket/{booked['booking_code']}"
    r = await admin_client.get(url)
    assert r.status_code == 200, r.text
    ticket = r.json()
    assert (ticket["status"], ticket["quantity"]) == ("confirmed", 2)
    assert (ticket["route_from"], ticket["route_to"]) == ("Quick A", "Quick B")
    assert (ticket["trip_start_time"], ticket["pickup_stop_name"]) == ("21:30:00", "Office A")
    assert ticket["pickup_time"] == "21:00:00"
    assert ticket["passenger"] == "A*** L***"
    for private in ("Ann", "912345678", "600000"):
        assert private not in r.text

    await admin_client.post(f"{URL}/trash", json={"ids": [booked["id"]]})
    assert (await admin_client.get(url)).status_code == 404


async def test_quick_ticket_unpaid_and_never_overbooks(admin_client, body) -> None:
    r = await admin_client.post(URL, json=body)
    assert r.status_code == 201, r.text
    assert (r.json()["status"], r.json()["payment_status"]) == ("confirmed", "unpaid")
    full = await admin_client.post(URL, json={**body, "quantity": 4, "total_price": 1200000})
    assert full.status_code == 422, full.text


async def test_closed_trip_only_when_staff_insist(admin_client, body) -> None:
    async with AsyncSessionLocal() as db:
        days = dict.fromkeys(("start_date", "end_date"), date(2031, 3, 4))
        db.add(TripBlock(trip_id=body["trip_id"], block_type="sold_out", **days))
        await db.commit()
    assert (await admin_client.post(URL, json=body)).status_code == 422
    # The website has no such switch.
    public = {**body, "allow_blocked": True}
    assert (await admin_client.post("/api/v1/bookings", json=public)).status_code == 422
    r = await admin_client.post(URL, json=public)
    assert (r.status_code, r.json()["status"]) == (201, "confirmed"), r.text
    # Closed or not, the bus has 5 seats.
    full = await admin_client.post(URL, json={**public, "quantity": 4, "total_price": 1200000})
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


@pytest_asyncio.fixture
async def others(body):
    """Trips next to the double cabin: single cabin, same time; sleeper; late single."""
    async with AsyncSessionLocal() as db:
        main = await db.get(Trip, body["trip_id"])
        single = Bus(name="VIP 22 cabin single", model_name="Cabin Single", seat_count=3)
        sleeper = Bus(name="Sleeper", model_name="Sleeper Bus", seat_count=40)
        db.add_all([single, sleeper])
        await db.flush()
        trips = [
            Trip(
                bus_id=bus.id, route_id=main.route_id, start_time=start,
                end_time=main.end_time, price=price,
            )
            for bus, start, price in (
                (single, time(21, 32), 200000),
                (sleeper, time(21, 30), 150000),
                (single, time(23, 0), 210000),
            )
        ]
        db.add_all(trips)
        await db.commit()
    yield [t.id for t in trips]
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Trip).where(Trip.id.in_([t.id for t in trips])))
        await db.execute(delete(Bus).where(Bus.id.in_([single.id, sleeper.id])))
        await db.commit()


def _edit(body, **changes):
    keep = ("customer_name", "customer_phone", "pickup_stop_id", "dropoff_stop_id", "quantity")
    return {**{k: body[k] for k in keep}, **changes}


async def _create_mixed(client, body, single):
    r = await client.post(
        URL,
        json={
            **body,
            "total_price": 800000,
            "extra_tickets": [{"trip_id": single, "quantity": 1}],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_two_double_cabins_and_one_single(admin_client, body, others) -> None:
    single, sleeper, late = others
    out = await _create_mixed(admin_client, body, single)
    assert (out["quantity"], out["total_price"]) == (2, 800000)
    assert out["extra_tickets"] == [{
        "trip_id": single, "quantity": 1, "final_unit_price": 200000,
        "bus_name": "VIP 22 cabin single",
    }]
    # The extra ticket holds a seat of the single cabin trip (3 seats).
    detail = await admin_client.get(f"/api/v1/public/trips/{single}", params={"date": "2031-03-04"})
    assert detail.json()["available_seats"] == 2
    full = await admin_client.post(
        URL, json={**body, "trip_id": single, "quantity": 3, "total_price": 600000}
    )
    assert full.status_code == 422, full.text
    # A trip that only has extra tickets cannot be deleted either.
    assert (await admin_client.delete(f"/api/v1/admin/trips/{single}")).status_code == 409
    async with AsyncSessionLocal() as db:
        d = await prepare_mail_details(db, out["id"], get_settings())
    assert d["ticket_type"] == "2 × Cabin + 1 × Cabin Single"
    assert d["quantity_label"].startswith("3 ")


async def test_only_cabins_leaving_together_can_be_mixed(admin_client, body, others) -> None:
    for trip_id, price in ((others[1], 150000), (others[2], 210000), (body["trip_id"], 300000)):
        r = await admin_client.post(
            URL,
            json={
                **body,
                "total_price": 600000 + price,
                "extra_tickets": [{"trip_id": trip_id, "quantity": 1}],
            },
        )
        assert r.status_code == 422, r.text


async def test_edit_changes_type_date_and_extras(admin_client, body, others) -> None:
    single, sleeper, _late = others
    r = await admin_client.post(URL, json=body)
    url = f"{URL}/{r.json()['id']}"
    # Add a single cabin, then swap: the kept type keeps the price given first.
    async with AsyncSessionLocal() as db:
        (await db.get(Trip, body["trip_id"])).price = 999000
        await db.commit()
    extra = [{"trip_id": single, "quantity": 1}]
    r = await admin_client.put(url, json=_edit(body, extra_tickets=extra))
    assert (r.status_code, r.json()["total_price"]) == (200, 800000), r.text
    # Clients that do not know about ticket types leave them alone.
    r = await admin_client.put(url, json=_edit(body))
    assert (r.json()["total_price"], len(r.json()["extra_tickets"])) == (800000, 1)
    swapped = _edit(
        body, trip_id=single, quantity=2,
        extra_tickets=[{"trip_id": body["trip_id"], "quantity": 1}],
    )
    r = await admin_client.put(url, json=swapped)
    assert (r.json()["trip_id"], r.json()["total_price"]) == (single, 700000), r.text
    # Another type and date: today's price.
    r = await admin_client.put(
        url, json=_edit(body, trip_id=sleeper, booking_date="2031-03-05", extra_tickets=[])
    )
    out = r.json()
    assert (out["trip_id"], out["booking_date"], out["total_price"], out["extra_tickets"]) == (
        sleeper, "2031-03-05", 300000, [],
    )


async def test_edit_to_a_closed_trip_only_when_staff_insist(admin_client, body, others) -> None:
    single = others[0]
    r = await admin_client.post(URL, json=body)
    url = f"{URL}/{r.json()['id']}"
    async with AsyncSessionLocal() as db:
        for trip_id in (body["trip_id"], single):
            days = dict.fromkeys(("start_date", "end_date"), date(2031, 3, 4))
            db.add(TripBlock(trip_id=trip_id, block_type="off_day", **days))
        await db.commit()
    # Its own trip was closed later: details still change without a question.
    assert (await admin_client.put(url, json=_edit(body, customer_name="Bob"))).status_code == 200
    moved = _edit(body, trip_id=single, extra_tickets=[])
    assert (await admin_client.put(url, json=moved)).status_code == 422
    r = await admin_client.put(url, json={**moved, "allow_blocked": True})
    assert (r.status_code, r.json()["trip_id"]) == (200, single), r.text
    # The single cabin bus has 3 seats, closed or not.
    r = await admin_client.put(url, json={**moved, "quantity": 4, "allow_blocked": True})
    assert r.status_code == 422 and "chỉ còn 3" in r.text


async def test_edit_never_overbooks_and_needs_unpaid(admin_client, body, others) -> None:
    single = others[0]
    out = await _create_mixed(admin_client, body, single)
    url = f"{URL}/{out['id']}"
    too_many = [{"trip_id": single, "quantity": 4}]
    r = await admin_client.put(url, json=_edit(body, extra_tickets=too_many))
    assert r.status_code == 422 and "Không đủ chỗ" in r.text
    await admin_client.patch(f"{url}/payment", json={"payment_status": "paid"})
    r = await admin_client.put(url, json=_edit(body, extra_tickets=[]))
    assert r.status_code == 422 and "đã thu tiền" in r.text
    # Contact details stay editable.
    r = await admin_client.put(
        url, json=_edit(body, customer_name="Bob", extra_tickets=[{"trip_id": single, "quantity": 1}])
    )
    assert (r.status_code, r.json()["customer_name"]) == (200, "Bob"), r.text


@pytest.mark.parametrize("send", [True, False])
async def test_edit_emails_only_when_asked(admin_client, body, monkeypatch, send) -> None:
    mails = []

    async def _mail(*args):
        mails.append(args[1])

    async def _contact(*_args, email, phone, **_kwargs):
        return email, phone

    monkeypatch.setattr(bookings_write, "bg_mail", _mail)
    monkeypatch.setattr(bookings_write, "_validated_contact", _contact)
    out = (await admin_client.post(URL, json=body)).json()
    r = await admin_client.put(
        f"{URL}/{out['id']}", json=_edit(body, customer_email="ann@example.com", send_email=send)
    )
    assert r.status_code == 200, r.text
    assert mails == (["approval"] if send else [])
