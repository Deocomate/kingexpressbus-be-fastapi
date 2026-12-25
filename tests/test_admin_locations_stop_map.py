"""Stops carry a Google Maps link and coordinates (migration 0019)."""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "alembic/versions/0019_stop_map_locations.py"
_spec = importlib.util.spec_from_file_location("migration_0019", _PATH)
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


@pytest.mark.parametrize(
    ("province", "name", "link"),
    [
        ("sapa", "Nhà Hàng Điểm Hẹn - Cốc San - Lào Cai", "xU8QaEUUrB7DsGJc7"),
        ("sapa", "458 Điện Biên Phủ - Sapa", "Sapa+Cosy+Hotel"),
        ("ha-noi", "19 Hàng Thiếc", "gMgzUbMmNgHCpszG9"),
        ("ha-noi", "208 Trần Quang Khải", "voFtY8mfhp1LPCaa9"),
        ("ninh-binh", "Mike's travel agency - Tam Cốc", "7CHNKdxAHuCrDpgS7"),
        ("ninh-binh", "Mr Khanh Travel Agency Ninh Binh", "dBSTCEdCrfcEUCEM7"),
        ("hue", "07 Đội Cung- TP Huế", "9iD59a1UrNMH14V29"),
        ("da-nang", "Số 28 đường 3/2- TP Đà Nẵng", "rVpo7iMNhKoVUCR16"),
        ("hoi-an", "105 Tôn Đức Thắng", "3AVWJQTSAwPP1cjj7"),
        ("phong-nha", "Central Backpacker Phong Nha", "8ajLq3mJzDEZMiqJA"),
    ],
)
def test_listed_places_match(province, name, link) -> None:
    assert link in migration.find_place(province, name)[0]


@pytest.mark.parametrize(
    ("province", "name"),
    [
        ("ha-noi", "210 Trần Quang Khải"),
        ("ninh-binh", "Travel Agency Tam Cốc"),
        ("sapa", "19 Hàng Thiếc"),
        ("ha-noi", None),
    ],
)
def test_other_places_are_left_alone(province, name) -> None:
    assert migration.find_place(province, name) is None


@pytest.mark.asyncio
async def test_update_without_map_fields_keeps_them(admin_client) -> None:
    async def create(path: str, **body) -> dict:
        body.setdefault("name", f"map-{uuid.uuid4().hex[:8]}")
        r = await admin_client.post(f"/api/v1/admin/{path}", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    province = await create("provinces")
    dtype = await create("district-types")
    district = await create(
        "districts", province_id=province["id"], district_type_id=dtype["id"]
    )
    stop = await create(
        "stops",
        district_id=district["id"],
        address="A",
        map_url="https://maps.app.goo.gl/abc",
        latitude=21.5,
        longitude=105.5,
    )
    url = f"/api/v1/admin/stops/{stop['id']}"
    base = {"district_id": district["id"], "name": stop["name"], "address": "B"}
    try:
        kept = (await admin_client.put(url, json=base)).json()
        assert (kept["address"], kept["map_url"], kept["latitude"]) == (
            "B",
            "https://maps.app.goo.gl/abc",
            21.5,
        )
        cleared = (await admin_client.put(url, json={**base, "map_url": None})).json()
        assert cleared["map_url"] is None
        bad = await admin_client.put(url, json={**base, "map_url": "javascript:alert(1)"})
        assert bad.status_code == 422
    finally:
        await admin_client.delete(url)
        await admin_client.delete(f"/api/v1/admin/districts/{district['id']}")
        await admin_client.delete(f"/api/v1/admin/district-types/{dtype['id']}")
        await admin_client.delete(f"/api/v1/admin/provinces/{province['id']}")
