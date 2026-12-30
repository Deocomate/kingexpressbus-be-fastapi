"""Public bus photos: only bus types with an active trip, photos from the admin."""

from __future__ import annotations

import uuid

import httpx
import pytest


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_public_buses_lists_only_running_types(admin_client) -> None:
    from app.main import app

    async def make(path: str, **body) -> dict:
        r = await admin_client.post(f"/api/v1/admin/{path}", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    start = await make("provinces", name=_name("start"))
    end = await make("provinces", name=_name("end"))
    route = await make(
        "routes",
        province_start_id=start["id"],
        province_end_id=end["id"],
        name=_name("route"),
    )
    photos = ["/a.jpg", "/b.jpg"]
    running = await make(
        "buses", name=_name("running"), seat_count=20, thumbnail_url="/a.jpg", image_list_url=photos
    )
    stopped = await make("buses", name=_name("stopped"), seat_count=20)
    unused = await make("buses", name=_name("unused"), seat_count=20)
    # Two trips on one bus type must still give one entry.
    for bus, is_active in ((running, True), (running, True), (stopped, False)):
        await make(
            "trips",
            bus_id=bus["id"],
            route_id=route["id"],
            start_time="08:00:00",
            end_time="12:00:00",
            price=180000,
            is_active=is_active,
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as public:
        r = await public.get("/api/v1/public/buses")
    assert r.status_code == 200, r.text
    ids = [bus["id"] for bus in r.json()]
    assert ids.count(running["id"]) == 1
    assert stopped["id"] not in ids
    assert unused["id"] not in ids
    item = next(bus for bus in r.json() if bus["id"] == running["id"])
    assert item == {
        "id": running["id"],
        "name": running["name"],
        "thumbnail_url": "/a.jpg",
        "image_list_url": photos,
    }
