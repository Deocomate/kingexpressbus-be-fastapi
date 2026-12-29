"""Admin CRUD coverage: trips + trip-blocks."""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest

pytestmark = pytest.mark.asyncio


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_route(admin_client) -> tuple[int, int, int]:
    start = await admin_client.post("/api/v1/admin/provinces", json={"name": _name("province")})
    end = await admin_client.post("/api/v1/admin/provinces", json={"name": _name("province")})
    route = await admin_client.post(
        "/api/v1/admin/routes",
        json={
            "province_start_id": start.json()["id"],
            "province_end_id": end.json()["id"],
            "name": _name("route"),
        },
    )
    return route.json()["id"], start.json()["id"], end.json()["id"]


async def _make_bus(admin_client) -> int:
    bus = await admin_client.post(
        "/api/v1/admin/buses",
        json={"name": _name("bus"), "seat_count": 16},
    )
    return bus.json()["id"]


async def test_trip_crud(admin_client) -> None:
    route_id, province_start_id, province_end_id = await _make_route(admin_client)
    bus_id = await _make_bus(admin_client)

    r = await admin_client.post(
        "/api/v1/admin/trips",
        json={
            "bus_id": bus_id,
            "route_id": route_id,
            "start_time": "08:00:00",
            "end_time": "12:00:00",
            "price": 180000,
        },
    )
    assert r.status_code == 201, r.text
    trip = r.json()
    trip_id = trip["id"]
    assert trip["price"] == 180000

    r = await admin_client.get("/api/v1/admin/trips", params={"route_id": route_id})
    assert r.status_code == 200
    listed = next(t for t in r.json()["items"] if t["id"] == trip_id)
    assert listed["route_name"]
    assert listed["bus_name"]
    assert listed["province_start_id"] == province_start_id
    assert listed["province_start_name"]
    assert listed["province_end_id"] == province_end_id
    assert listed["province_end_name"]

    r = await admin_client.get(
        "/api/v1/admin/trips",
        params={
            "province_start_id": province_start_id,
            "province_end_id": province_end_id,
        },
    )
    assert r.status_code == 200
    assert any(t["id"] == trip_id for t in r.json()["items"])

    r = await admin_client.get(
        "/api/v1/admin/trips", params={"province_id": province_start_id}
    )
    assert r.status_code == 200
    assert any(t["id"] == trip_id for t in r.json()["items"])

    r = await admin_client.get(f"/api/v1/admin/trips/{trip_id}")
    assert r.status_code == 200

    r = await admin_client.put(
        f"/api/v1/admin/trips/{trip_id}",
        json={
            "bus_id": bus_id,
            "route_id": route_id,
            "start_time": "09:00:00",
            "end_time": "13:00:00",
            "price": 190000,
            "is_active": False,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False
    assert r.json()["price"] == 190000

    r = await admin_client.delete(f"/api/v1/admin/trips/{trip_id}")
    assert r.status_code == 200

    r = await admin_client.delete(f"/api/v1/admin/routes/{route_id}")
    assert r.status_code == 200
    r = await admin_client.delete(f"/api/v1/admin/buses/{bus_id}")
    assert r.status_code == 200


async def test_trip_block_crud(admin_client) -> None:
    route_id, _, _ = await _make_route(admin_client)
    bus_id = await _make_bus(admin_client)
    trip = await admin_client.post(
        "/api/v1/admin/trips",
        json={
            "bus_id": bus_id,
            "route_id": route_id,
            "start_time": "08:00:00",
            "end_time": "12:00:00",
        },
    )
    trip_id = trip.json()["id"]

    r = await admin_client.post(
        "/api/v1/admin/trip-blocks",
        json={
            "trip_id": trip_id,
            "start_date": "2026-09-01",
            "end_date": "2026-09-03",
            "block_type": "off_day",
            "note": "Maintenance",
        },
    )
    assert r.status_code == 201, r.text
    block = r.json()
    block_id = block["id"]

    r = await admin_client.get("/api/v1/admin/trip-blocks", params={"trip_id": trip_id})
    assert r.status_code == 200
    assert any(b["id"] == block_id for b in r.json()["items"])

    r = await admin_client.put(
        f"/api/v1/admin/trip-blocks/{block_id}",
        json={
            "trip_id": trip_id,
            "start_date": "2026-09-01",
            "end_date": "2026-09-05",
            "block_type": "sold_out",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["block_type"] == "sold_out"

    r = await admin_client.post(
        "/api/v1/admin/trip-blocks",
        json={
            "trip_id": trip_id,
            "start_date": "2026-09-05",
            "end_date": "2026-09-01",
            "block_type": "off_day",
        },
    )
    assert r.status_code == 422  # end_date before start_date rejected

    r = await admin_client.delete(f"/api/v1/admin/trip-blocks/{block_id}")
    assert r.status_code == 200

    r = await admin_client.delete(f"/api/v1/admin/trips/{trip_id}")
    assert r.status_code == 200


async def _make_bookable_trip(admin_client) -> dict:
    """Booking payload (minus the date) for a new trip on its own route."""
    route_id, province_id, _ = await _make_route(admin_client)
    bus_id = await _make_bus(admin_client)
    district_type = await admin_client.post(
        "/api/v1/admin/district-types", json={"name": _name("dtype")}
    )
    district = await admin_client.post(
        "/api/v1/admin/districts",
        json={
            "province_id": province_id,
            "district_type_id": district_type.json()["id"],
            "name": _name("district"),
        },
    )
    stops = {}
    for stop_type in ("pickup", "dropoff"):
        stop = await admin_client.post(
            "/api/v1/admin/stops",
            json={
                "district_id": district.json()["id"],
                "name": _name(stop_type),
                "address": "Stop St",
            },
        )
        stops[stop_type] = stop.json()["id"]
        await admin_client.post(
            f"/api/v1/admin/routes/{route_id}/stops",
            json={"stop_id": stops[stop_type], "stop_type": stop_type},
        )
    trip = await admin_client.post(
        "/api/v1/admin/trips",
        json={
            "bus_id": bus_id,
            "route_id": route_id,
            "start_time": "08:00:00",
            "end_time": "12:00:00",
            "price": 150000,
        },
    )
    return {
        "trip_id": trip.json()["id"],
        "quantity": 1,
        "customer_name": "Holiday Guest",
        "customer_phone": "0912345678",
        "pickup_stop_id": stops["pickup"],
        "dropoff_stop_id": stops["dropoff"],
        "total_price": 150000,
        "payment_method": "cash_on_pickup",
    }


async def test_block_without_trip_closes_every_trip(admin_client) -> None:
    first = await _make_bookable_trip(admin_client)
    second = await _make_bookable_trip(admin_client)
    trip_ids = (first["trip_id"], second["trip_id"])

    async def state(trip_id: int, day: str) -> tuple:
        r = await admin_client.get(f"/api/v1/public/trips/{trip_id}", params={"date": day})
        assert r.status_code == 200, r.text
        return r.json()["is_blocked"], r.json()["block_type"], r.json()["available_seats"]

    async def block(trip_id: int | None, block_type: str) -> int:
        r = await admin_client.post(
            "/api/v1/admin/trip-blocks",
            json={
                "trip_id": trip_id,
                "start_date": "2031-02-03",
                "end_date": "2031-02-05",
                "block_type": block_type,
            },
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    all_id = await block(None, "sold_out")
    try:
        for trip_id in trip_ids:
            assert await state(trip_id, "2031-02-03") == (True, "sold_out", 0)
            assert await state(trip_id, "2031-02-05") == (True, "sold_out", 0)
            assert await state(trip_id, "2031-02-06") == (False, None, 16)

        r = await admin_client.post(
            "/api/v1/bookings", json={**first, "booking_date": "2031-02-04"}
        )
        assert r.status_code == 422, r.text
        assert "blocked" in r.text

        # A trip's own block is the one shown for that trip only.
        await block(trip_ids[0], "off_day")
        assert (await state(trip_ids[0], "2031-02-04"))[1] == "off_day"
        assert (await state(trip_ids[1], "2031-02-04"))[1] == "sold_out"

        r = await admin_client.get("/api/v1/admin/trip-blocks", params={"all_trips": True})
        assert [b["id"] for b in r.json()["items"]] == [all_id]
        r = await admin_client.get(
            "/api/v1/admin/trip-blocks", params={"trip_id": trip_ids[1]}
        )
        assert r.json()["items"] == []
    finally:
        await admin_client.delete(f"/api/v1/admin/trip-blocks/{all_id}")

    assert await state(trip_ids[1], "2031-02-04") == (False, None, 16)
    r = await admin_client.post(
        "/api/v1/bookings", json={**second, "booking_date": "2031-02-04"}
    )
    assert r.status_code == 201, r.text


async def test_online_booking_closes_30_minutes_before_departure(admin_client, monkeypatch) -> None:
    trip = await _make_bookable_trip(admin_client)  # leaves 08:00 in Vietnam
    body = {**trip, "booking_date": "2031-02-04"}
    url = f"/api/v1/public/trips/{trip['trip_id']}"

    def set_now(hour: int, minute: int) -> None:
        monkeypatch.setattr(
            "app.application.booking.payment_expiry._utcnow",
            lambda: datetime(2031, 2, 4, hour, minute),
        )

    async def state(day: str) -> tuple[bool, bool]:
        trip_out = (await admin_client.get(url, params={"date": day})).json()
        return trip_out["is_booking_closed"], trip_out["is_departed"]

    set_now(0, 29)  # 07:29 in Vietnam
    assert await state("2031-02-04") == (False, False)
    assert (await admin_client.post("/api/v1/bookings", json=body)).status_code == 201

    set_now(0, 30)  # 07:30 in Vietnam
    assert await state("2031-02-04") == (True, False)
    assert await state("2031-02-05") == (False, False)
    r = await admin_client.post("/api/v1/bookings", json=body)
    assert r.status_code == 410, r.text

    set_now(1, 0)  # 08:00 in Vietnam
    assert await state("2031-02-04") == (True, True)
    assert await state("2031-02-03") == (True, True)
    r = await admin_client.post("/api/v1/bookings", json=body)
    assert r.status_code == 410, r.text

    # Staff can still record a passenger who boarded without a ticket.
    r = await admin_client.post("/api/v1/admin/bookings", json=body)
    assert r.status_code == 201, r.text


async def test_block_must_say_which_trips(admin_client) -> None:
    """Leaving trip_id out must fail, not close every trip."""
    r = await admin_client.post(
        "/api/v1/admin/trip-blocks",
        json={
            "start_date": "2031-02-03",
            "end_date": "2031-02-05",
            "block_type": "sold_out",
        },
    )
    assert r.status_code == 422


async def test_block_pages_never_repeat_or_skip(admin_client) -> None:
    trip = await _make_bookable_trip(admin_client)
    created = set()
    for _ in range(30):
        r = await admin_client.post(
            "/api/v1/admin/trip-blocks",
            json={
                "trip_id": trip["trip_id"],
                "start_date": "2032-03-04",
                "end_date": "2032-03-04",
                "block_type": "sold_out",
            },
        )
        created.add(r.json()["id"])
    seen: list[int] = []
    for page in range(1, 6):
        r = await admin_client.get(
            "/api/v1/admin/trip-blocks",
            params={"trip_id": trip["trip_id"], "page": page, "page_size": 7},
        )
        seen += [b["id"] for b in r.json()["items"]]
    assert seen == sorted(created, reverse=True)
