"""Public route detail exposes admin SEO copy (sanitized) and ordered stops."""

from __future__ import annotations

import uuid

import httpx
import pytest

def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_route_detail_mapper_sanitizes_content() -> None:
    from types import SimpleNamespace

    from app.application.website.public_content import RouteStopRow
    from app.presentation.api.v1.public_mappers import route_detail_to_out

    route = SimpleNamespace(
        id=1,
        name="Hà Nội - Sapa",
        slug="ha-noi-sapa",
        province_start_id=1,
        province_end_id=2,
        duration="6h",
        distance_km=315,
        price_default=290000,
        thumbnail_url=None,
        available_hotel_pickup=True,
        priority=10,
        title="Xe giường nằm Hà Nội Sapa",
        description="Mô tả",
        content="<p>Lộ trình</p><script>alert(1)</script>",
        image_list_url=["/a.jpg"],
    )
    stops = [
        RouteStopRow(
            stop_id=5,
            name="Văn phòng Hà Nội",
            address="1 Hàng Bạc",
            stop_type="pickup",
            district_name="Hoàn Kiếm",
            province_name="Hà Nội",
        )
    ]

    out = route_detail_to_out(route, stops)

    assert out.title == "Xe giường nằm Hà Nội Sapa"
    assert "<p>Lộ trình</p>" in out.content
    assert "<script>" not in out.content
    assert out.stops[0].district_name == "Hoàn Kiếm"
    assert out.stops[0].stop_type == "pickup"


@pytest.mark.asyncio
async def test_public_route_detail_includes_stops(admin_client) -> None:
    from app.main import app

    start = (await admin_client.post("/api/v1/admin/provinces", json={"name": _name("start")})).json()
    end = (await admin_client.post("/api/v1/admin/provinces", json={"name": _name("end")})).json()
    route = (
        await admin_client.post(
            "/api/v1/admin/routes",
            json={
                "province_start_id": start["id"],
                "province_end_id": end["id"],
                "name": _name("route"),
                "price_default": 250000,
                "title": "SEO title",
                "description": "SEO description",
                "content": "<h2>Lộ trình</h2><script>x()</script>",
            },
        )
    ).json()
    dtype = (await admin_client.post("/api/v1/admin/district-types", json={"name": _name("dt")})).json()
    district = (
        await admin_client.post(
            "/api/v1/admin/districts",
            json={"province_id": start["id"], "district_type_id": dtype["id"], "name": _name("d")},
        )
    ).json()
    stop = (
        await admin_client.post(
            "/api/v1/admin/stops",
            json={
                "district_id": district["id"],
                "name": _name("stop"),
                "address": "12 Phố Huế",
                "map_url": "https://maps.app.goo.gl/abc",
                "latitude": 21.0335,
                "longitude": 105.8478889,
            },
        )
    ).json()
    r = await admin_client.post(
        f"/api/v1/admin/routes/{route['id']}/stops",
        json={"stop_id": stop["id"], "stop_type": "pickup"},
    )
    assert r.status_code == 201, r.text

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as public:
            r = await public.get(f"/api/v1/public/routes/{route['slug']}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["title"] == "SEO title"
        assert body["description"] == "SEO description"
        assert "<h2>Lộ trình</h2>" in body["content"]
        assert "<script>" not in body["content"]
        assert body["stops"] == [
            {
                "stop_id": stop["id"],
                "name": stop["name"],
                "address": "12 Phố Huế",
                "stop_type": "pickup",
                "district_name": district["name"],
                "province_name": start["name"],
                "map_url": "https://maps.app.goo.gl/abc",
                "latitude": 21.0335,
                "longitude": 105.8478889,
            }
        ]
    finally:
        await admin_client.delete(f"/api/v1/admin/routes/{route['id']}")
        await admin_client.delete(f"/api/v1/admin/stops/{stop['id']}")
        await admin_client.delete(f"/api/v1/admin/districts/{district['id']}")
        await admin_client.delete(f"/api/v1/admin/district-types/{dtype['id']}")
        await admin_client.delete(f"/api/v1/admin/provinces/{start['id']}")
        await admin_client.delete(f"/api/v1/admin/provinces/{end['id']}")
