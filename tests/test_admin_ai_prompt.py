"""Copy-paste AI prompt: live data, house rules, auth."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest
from fastapi.testclient import TestClient

from app.application.ai_prompt import builder
from app.core.config import Settings, get_settings
from app.main import app

URL = "/api/v1/admin/ai-prompt"


@pytest.mark.parametrize(
    ("start", "end", "duration", "expected"),
    [
        (time(7), time(13, 15), "6h - 7h 30m", "07:00→13:15"),
        (time(22), time(5, 30), "6h", "22:00→05:30(+1)"),
        (time(14), time(15, 30), "25h 30m", "14:00→15:30(+1)"),
        (time(6), time(10, 30), "04:30:00", "06:00→10:30"),
        (time(8), time(10), None, "08:00→10:00"),
    ],
)
def test_leg_shows_the_day_of_arrival(start, end, duration, expected) -> None:
    assert builder._leg(start, end, duration) == expected


async def _create(client, path: str, body: dict) -> int:
    res = await client.post(f"/api/v1/admin/{path}", json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


async def test_prompt_follows_the_data(admin_client) -> None:
    a = await _create(admin_client, "provinces", {"name": "Prompt A", "slug": "prompt-a"})
    b = await _create(admin_client, "provinces", {"name": "Prompt B", "slug": "prompt-b"})
    bus = await _create(
        admin_client,
        "buses",
        {"name": "VIP 22 cabin double", "model_name": "Prompt Cabin Double", "seat_count": 20},
    )
    route = await _create(
        admin_client,
        "routes",
        {
            "name": "Prompt A - Prompt B",
            "slug": "prompt-a-prompt-b",
            "province_start_id": a,
            "province_end_id": b,
            "duration": "7h",
        },
    )
    trip = await _create(
        admin_client,
        "trips",
        {
            "route_id": route,
            "bus_id": bus,
            "start_time": "22:00:00",
            "end_time": "05:00:00",
            "price": 580000,
        },
    )
    try:
        text = (await admin_client.get(URL)).json()["prompt"]
        assert "## Prompt A - Prompt B" in text
        assert (
            "- Prompt Cabin Double, 580,000 VND per cabin (2 people): 22:00→05:00(+1)" in text
        )
        assert "[EN] 1." in text  # house messages

        day = (date.today() + timedelta(days=3)).isoformat()
        res = await admin_client.post(
            "/api/v1/admin/trip-blocks",
            json={"trip_id": trip, "start_date": day, "end_date": day, "block_type": "sold_out"},
        )
        assert res.status_code in (200, 201), res.text
        text = (await admin_client.get(URL)).json()["prompt"]
        assert "Prompt A - Prompt B 22:00 Prompt Cabin Double" in text.split("# CLOSED DATES")[1]
    finally:
        await admin_client.delete(f"/api/v1/admin/trips/{trip}")
        await admin_client.delete(f"/api/v1/admin/routes/{route}")
        await admin_client.delete(f"/api/v1/admin/buses/{bus}")
        for p in (a, b):
            await admin_client.delete(f"/api/v1/admin/provinces/{p}")


async def test_house_rules_are_saved_into_the_prompt(admin_client) -> None:
    first = (await admin_client.get(URL)).json()
    assert first["house_rules"] and first["house_rules"].strip() in first["prompt"]

    res = await admin_client.put(f"{URL}/house-rules", json={"house_rules": " Trẻ em ĐẶC BIỆT "})
    assert res.status_code == 200, res.text
    assert res.json()["house_rules"] == "Trẻ em ĐẶC BIỆT"
    assert "Trẻ em ĐẶC BIỆT" in (await admin_client.get(URL)).json()["prompt"]
    # Emptied on purpose: the default text must not come back.
    await admin_client.put(f"{URL}/house-rules", json={"house_rules": ""})
    assert (await admin_client.get(URL)).json()["house_rules"] == ""
    await admin_client.put(f"{URL}/house-rules", json={"house_rules": first["house_rules"]})


async def test_transfer_details_only_when_configured(admin_client) -> None:
    def settings(**extra) -> Settings:
        return get_settings().model_copy(
            update={
                "sepay_bank_name": "MBBank",
                "sepay_bank_account": "0123456789",
                "sepay_payment_prefix": "KEB",
                **extra,
            }
        )

    try:
        app.dependency_overrides[get_settings] = lambda: settings(sepay_webhook_api_key="k")
        text = (await admin_client.get(URL)).json()["prompt"]
        assert "0123456789" in text and "*KEBWEB12345678*" in text
        app.dependency_overrides[get_settings] = lambda: settings(sepay_webhook_api_key="")
        assert "0123456789" not in (await admin_client.get(URL)).json()["prompt"]
    finally:
        app.dependency_overrides.pop(get_settings, None)


def test_requires_admin() -> None:
    assert TestClient(app).get(URL).status_code in (401, 403)
