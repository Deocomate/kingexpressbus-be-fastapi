"""Admin message templates: CRUD, search, reorder, auth."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

URL = "/api/v1/admin/message-templates"


async def test_crud_search_and_reorder(admin_client) -> None:
    # Migration 0018 seeds the ready-made templates, in this order.
    items = (await admin_client.get(URL)).json()["items"]
    assert [i["title"][:7] for i in items] == [f"[EN] {n}." for n in range(1, 6)]
    seeded = [i["id"] for i in items]

    content = "Dạ em chào anh/chị 👋\nXe đón lúc 21:30 ạ."
    first = await admin_client.post(URL, json={"title": " Giờ đón ", "content": content})
    assert first.status_code == 201, first.text
    assert first.json()["title"] == "Giờ đón"
    assert first.json()["content"] == content
    second = await admin_client.post(URL, json={"title": "Cảm ơn", "content": "Giảm 50%"})
    a, b = first.json()["id"], second.json()["id"]

    async def ids(**params):
        res = await admin_client.get(URL, params=params)
        return [i["id"] for i in res.json()["items"]]

    assert await ids() == [b, a, *seeded]
    assert await ids(q="21:30") == [a]
    assert await ids(q="%") == [b]

    res = await admin_client.post(f"{URL}/reorder", json={"ids": [a, b, *seeded]})
    assert res.status_code == 200, res.text
    assert await ids() == [a, b, *seeded]

    res = await admin_client.put(f"{URL}/{a}", json={"title": "Đón khách", "content": "x"})
    assert res.json()["title"] == "Đón khách"
    for item_id in (a, b):
        assert (await admin_client.delete(f"{URL}/{item_id}")).status_code == 200
    assert (await admin_client.delete(f"{URL}/{a}")).status_code == 404


async def test_blank_content_rejected(admin_client) -> None:
    res = await admin_client.post(URL, json={"title": "A", "content": "  \n "})
    assert res.status_code == 422


def test_requires_admin() -> None:
    assert TestClient(app).get(URL).status_code in (401, 403)
