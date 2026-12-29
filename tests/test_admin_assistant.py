"""Staff assistant through the API, with a scripted model instead of OpenRouter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update

from app.application.assistant import agent, scope, setup
from app.core.config import get_settings
from app.infrastructure.llm.openrouter import LlmError, LlmReply
from app.infrastructure.persistence.models import (
    AssistantAction,
    AssistantSession,
    AssistantSettings,
    HolidaySurcharge,
    TripBlock,
)
from app.infrastructure.persistence.session import AsyncSessionLocal

URL = "/api/v1/admin/assistant"
TODAY = date.today()
SETTINGS = {"daily_budget_usd": 1, "confirm_mode": "smart"}


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


class FakeModel:
    """Plays the queued replies and keeps what it was sent."""

    def __init__(self) -> None:
        self.replies: list = []
        self.seen: list[list[dict]] = []

    def will(self, *replies) -> None:
        self.replies += replies

    async def chat(self, messages, tools, on_delta=None) -> LlmReply:
        on_delta("thinking", "Để xem ")
        on_delta("thinking", "nào")
        self.seen.append(json.loads(json.dumps(messages)))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, LlmReply):
            return reply
        if isinstance(reply, str):
            on_delta("text", reply)
            return LlmReply(text=reply, model="fake", cost_usd=0.001, prompt_tokens=100)
        calls = [
            {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
            for i, (n, a) in enumerate(reply)
        ]
        for name, _ in reply:
            on_delta("tool", name)
        return LlmReply(text="", tool_calls=calls, model="fake", cost_usd=0.001, prompt_tokens=100)


@pytest_asyncio.fixture
async def model(monkeypatch) -> FakeModel:
    fake = FakeModel()
    monkeypatch.setattr(agent, "make_model", lambda settings, key: fake)
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "sk-or-from-env-0000")
    async with AsyncSessionLocal() as db:
        for table in (AssistantAction, AssistantSession, AssistantSettings, TripBlock, HolidaySurcharge):
            await db.execute(delete(table))
        await db.commit()
    return fake


@pytest_asyncio.fixture(scope="module")
async def trips() -> AsyncIterator[dict]:
    """Bot A - Bot B at 07:00 and 22:00, Bot B - Bot A at 08:00."""
    from datetime import time

    from app.infrastructure.persistence.models import Bus, Province, Route, Trip

    async with AsyncSessionLocal() as db:
        a = Province(name="Bot A", slug="bot-a", priority=0)
        b = Province(name="Bot B", slug="bot-b", priority=0)
        bus = Bus(name="Bot Cabin", seat_count=20, priority=0)
        db.add_all([a, b, bus])
        await db.flush()
        there = Route(name="Bot A - Bot B", slug="bot-ab", province_start_id=a.id, province_end_id=b.id)
        back = Route(name="Bot B - Bot A", slug="bot-ba", province_start_id=b.id, province_end_id=a.id)
        db.add_all([there, back])
        await db.flush()
        rows = {
            name: Trip(bus_id=bus.id, route_id=r.id, start_time=time(h), end_time=time(h + 1), price=p)
            for name, r, h, p in (
                ("early", there, 7, 250_000), ("late", there, 22, 300_000), ("back", back, 8, 250_000)
            )
        }  # fmt: skip
        db.add_all(rows.values())
        await db.commit()
        yield {name: t.id for name, t in rows.items()}


async def say(client, text: str, **extra) -> dict:
    res = await client.post(f"{URL}/chat", json={"message": text, **extra})
    assert res.status_code == 200, res.text
    return res.json()["messages"][-1]


async def closed(client, trip_id: int, n: int) -> str | None:
    res = await client.get(f"/api/v1/public/trips/{trip_id}", params={"date": day(n)})
    return res.json()["block_type"]


async def price(client, trip_id: int, n: int) -> int:
    res = await client.get(f"/api/v1/public/trips/{trip_id}/price", params={"date": day(n)})
    return res.json()["final_unit_price"]


async def blocks() -> list[tuple]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(TripBlock).order_by(TripBlock.trip_id, TripBlock.start_date))
        return [
            (b.trip_id, (b.start_date - TODAY).days, (b.end_date - TODAY).days, b.block_type)
            for b in rows
        ]


def close(routes, first: int, last: int | None = None, **extra) -> tuple[str, dict]:
    dates = day(first) if last is None else f"{day(first)}..{day(last)}"
    return "close_trips", {
        "routes": routes, "dates": [dates], "type": "sold_out", "last_step": True, **extra
    }  # fmt: skip


AB = ["Bot A - Bot B"]


async def test_close_needs_one_model_call_and_can_be_undone(admin_client, model, trips) -> None:
    model.will([close(AB, 1, times=["22:00"])])
    answer = await say(admin_client, "hết vé 22h Bot A đi Bot B mai")
    assert len(model.seen) == 1  # the server writes the answer itself
    action = answer["actions"][0]
    assert (answer["body"], action["status"]) == ("", "applied")
    assert await closed(admin_client, trips["late"], 1) == "sold_out"
    assert await closed(admin_client, trips["early"], 1) is None
    assert await closed(admin_client, trips["late"], 2) is None

    res = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert res.json()["status"] == "undone"
    assert await blocks() == []
    again = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert again.status_code == 409

    log = (await admin_client.get(f"{URL}/actions")).json()
    assert (log["total"], log["items"][0]["user_name"]) == (1, "Admin")


async def test_closing_again_only_adds_missing_days(admin_client, model, trips) -> None:
    model.will([close(AB, 1, 3, times=["22:00"])], [close(AB, 2, 5, times=["22:00"])])
    await say(admin_client, "a")
    await say(admin_client, "b")
    late = trips["late"]
    assert await blocks() == [(late, 1, 3, "sold_out"), (late, 4, 5, "sold_out")]

    # The other kind takes over its days only; undo puts the old rows back.
    model.will([close(AB, 3, 4, times=["22:00"], type="off_day")])
    await say(admin_client, "c")
    assert [await closed(admin_client, late, n) for n in range(1, 7)] == [
        "sold_out", "sold_out", "off_day", "off_day", "sold_out", None,
    ]  # fmt: skip
    assert (await say(admin_client, "Hoàn tác"))["body"].startswith("Đã hoàn tác")
    assert await blocks() == [(late, 1, 3, "sold_out"), (late, 4, 5, "sold_out")]
    assert len(model.seen) == 3  # "hoàn tác" never reached the model


async def test_open_part_of_an_all_trips_closure(admin_client, model, trips) -> None:
    async with AsyncSessionLocal() as db:
        first, last = TODAY + timedelta(days=1), TODAY + timedelta(days=5)
        db.add(TripBlock(trip_id=None, start_date=first, end_date=last, block_type="sold_out"))
        await db.commit()
    before = await blocks()
    args = {"routes": AB, "times": ["07:00"], "dates": [day(2)], "last_step": True}
    model.will([("open_trips", args)])
    answer = await say(admin_client, "mở chuyến 7h")
    assert answer["actions"][0]["status"] == "applied"
    assert await closed(admin_client, trips["early"], 2) is None
    assert await closed(admin_client, trips["early"], 3) == "sold_out"
    assert await closed(admin_client, trips["late"], 2) == "sold_out"
    assert await closed(admin_client, trips["back"], 2) == "sold_out"
    await say(admin_client, "undo")
    assert await blocks() == before


async def test_all_trips_wait_for_a_click(admin_client, model, trips) -> None:
    model.will([close(["*"], 1)])
    answer = await say(admin_client, "khoá hết ngày mai")
    action = answer["actions"][0]
    assert action["status"] == "pending"
    assert await blocks() == []
    res = await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
    assert res.json()["status"] == "applied"
    assert await blocks() == [(None, 1, 1, "sold_out")]
    res = await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
    assert res.status_code == 409


def surcharge(**extra) -> tuple[str, dict]:
    return "add_surcharge", {
        "name": "Phụ thu lễ", "routes": AB, "dates": [f"{day(1)}..{day(2)}"], "amount": 50000,
        "last_step": True, **extra,
    }  # fmt: skip


async def test_surcharge_of_one_trip(admin_client, model, trips) -> None:
    model.will([surcharge(times=["22:00"])])
    answer = await say(admin_client, "phụ thu 50k chuyến 22h")
    assert answer["actions"][0]["status"] == "pending"
    assert await price(admin_client, trips["late"], 1) == 300_000

    assert (await say(admin_client, "ok"))["body"].startswith("Đã làm")
    assert len(model.seen) == 1  # confirming is free
    assert await price(admin_client, trips["late"], 1) == 350_000
    assert await price(admin_client, trips["late"], 3) == 300_000
    assert await price(admin_client, trips["early"], 1) == 250_000

    # Same total for the search page and for the stored split of a booking.
    detail = await admin_client.get(f"/api/v1/public/trips/{trips['late']}", params={"date": day(1)})
    split = detail.json()["price_breakdown"]
    assert split["global_surcharge_unit"] + split["route_surcharge_unit"] == 50_000

    # The form on the surcharge page shows the single trips and keeps them.
    row = (await admin_client.get("/api/v1/admin/surcharges")).json()["items"][0]
    assert row["trip_amounts"] == [
        {"trip_id": trips["late"], "label": "Bot A - Bot B 22:00 Bot Cabin", "amount": 50_000}
    ]
    res = await admin_client.put(f"/api/v1/admin/surcharges/{row['id']}", json={**row, "name": "X"})
    assert res.status_code == 200 and res.json()["trip_amounts"] == row["trip_amounts"]

    await say(admin_client, "hoàn tác")
    assert await price(admin_client, trips["late"], 1) == 300_000


async def test_surcharge_replaces_the_old_one(admin_client, model, trips) -> None:
    model.will([surcharge()], [surcharge(amount=80000, replaces="phụ thu lễ")])
    await say(admin_client, "a")
    await say(admin_client, "ok")
    assert await price(admin_client, trips["early"], 1) == 300_000
    await say(admin_client, "đổi lên 80k")
    await say(admin_client, "ok")
    assert await price(admin_client, trips["early"], 1) == 330_000  # not 380.000
    await say(admin_client, "hoàn tác")
    assert await price(admin_client, trips["early"], 1) == 300_000


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ({"amount": 50}, "không hợp lý"),
        ({"amount": None, "price": 200_000}, "chỉ tăng được"),
        ({"percent": 10}, "đúng một trong"),
        ({"replaces": "Tết"}, "không có phụ thu"),
    ],
)
async def test_bad_surcharge_goes_back_to_the_model(admin_client, model, trips, args, error) -> None:
    model.will([surcharge(**args)], "Bạn kiểm tra lại giúp tôi.")
    answer = await say(admin_client, "phụ thu")
    assert answer["actions"] == []
    assert error in model.seen[1][-1]["content"]


async def test_base_price(admin_client, model, trips) -> None:
    args = {"routes": AB, "percent": 10, "last_step": True}
    model.will([("set_base_price", args)])
    action = (await say(admin_client, "tăng 10%"))["actions"][0]
    assert [r["value"] for r in action["card"]["rows"]] == [
        "250.000đ → 280.000đ", "300.000đ → 330.000đ",
    ]  # fmt: skip
    await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
    assert await price(admin_client, trips["late"], 1) == 330_000

    # Edited by hand since: undo must not overwrite it.
    path = f"/api/v1/admin/trips/{trips['late']}"
    trip = (await admin_client.get(path)).json()
    await admin_client.put(path, json={**trip, "price": 400_000})
    res = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert res.status_code == 409
    assert await price(admin_client, trips["early"], 1) == 280_000
    await admin_client.put(path, json={**trip, "price": 330_000})
    res = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert res.status_code == 200
    assert await price(admin_client, trips["late"], 1) == 300_000


async def test_wrong_day_is_caught(admin_client, model, trips) -> None:
    model.will([close(AB, 6)], [close(AB, 1)])
    answer = await say(admin_client, "khoá Bot A Bot B ngày mai")
    assert "Nhân viên nói ngày" in model.seen[1][-1]["content"]
    assert answer["actions"][0]["status"] == "applied"
    assert {b[1] for b in await blocks()} == {1}

    # A model that insists needs a person, even for a small change.
    model.will([close(["Bot B - Bot A"], 6)], [close(["Bot B - Bot A"], 6)])
    answer = await say(admin_client, "khoá Bot B Bot A ngày mai")
    assert answer["actions"][0]["status"] == "pending"


async def test_a_claim_without_a_tool_is_not_shown(admin_client, model, trips) -> None:
    model.will("Đã khoá chuyến 22:00 rồi ạ.", [close(AB, 1)])
    assert (await say(admin_client, "khoá"))["actions"][0]["status"] == "applied"
    model.will("Đã khoá rồi.", "Đã khoá rồi.")
    answer = await say(admin_client, "khoá nữa")
    assert answer["is_error"] and "Đã khoá" not in answer["body"]


async def test_model_failure_after_a_finished_step(admin_client, model, trips) -> None:
    model.will([close(AB, 1, last_step=False)], LlmError("x", retryable=False, code=402))
    answer = await say(admin_client, "khoá rồi làm tiếp")
    assert answer["actions"][0]["status"] == "applied"
    assert "hết tiền" in answer["body"]
    model.will(LlmError("x", retryable=False, code=403))
    assert "model khác" in (await say(admin_client, "khoá"))["body"]


async def test_new_request_replaces_a_waiting_one(admin_client, model, trips) -> None:
    model.will([surcharge()], [surcharge(amount=60000)])
    first = (await say(admin_client, "50k"))["actions"][0]
    second = (await say(admin_client, "60k"))["actions"][0]
    res = await admin_client.post(f"{URL}/actions/{first['id']}/confirm")
    assert res.status_code == 409
    async with AsyncSessionLocal() as db:
        old = datetime.now() - timedelta(days=1)
        await db.execute(update(AssistantAction).values(created_at=old))
        await db.commit()
    res = await admin_client.post(f"{URL}/actions/{second['id']}/confirm")
    assert "30 phút" in res.json()["detail"]
    assert await price(admin_client, trips["early"], 1) == 250_000


async def test_history_is_short_and_replays_changes_as_calls(admin_client, model, trips) -> None:
    model.will(*[f"Trả lời {i}" for i in range(6)])
    for i in range(6):
        await say(admin_client, f"câu hỏi {i}")
    roles = [m["role"] for m in model.seen[-1]]
    assert roles == ["system", *["user", "assistant"] * 3, "user"]

    model.will([close(AB, 1)], "Xin chào")
    await say(admin_client, "khoá", new_session=True)
    await say(admin_client, "chào")
    history = model.seen[-1]
    assert [m["role"] for m in history] == [
        "system", "user", "assistant", "tool", "assistant", "user",
    ]  # fmt: skip
    assert history[2]["tool_calls"][0]["function"]["name"] == "close_trips"
    assert history[3]["content"].startswith("ĐÃ LÀM")


async def test_session_closes_by_itself(admin_client, model, trips) -> None:
    model.will("một", "hai", "ba")
    await say(admin_client, "a")
    first = (await admin_client.get(f"{URL}/chat")).json()
    assert (len(first["messages"]), first["turns_left"]) == (2, agent.SESSION_TURNS - 1)
    async with AsyncSessionLocal() as db:
        await db.execute(update(AssistantSession).values(turns=agent.SESSION_TURNS))
        await db.commit()
    assert (await admin_client.get(f"{URL}/chat")).json()["messages"] == []
    await say(admin_client, "b")
    assert (await admin_client.get(f"{URL}/chat")).json()["session_id"] != first["session_id"]
    async with AsyncSessionLocal() as db:
        await db.execute(update(AssistantSession).values(last_at=datetime(2026, 1, 1)))
        await db.commit()
    assert (await admin_client.get(f"{URL}/chat")).json()["messages"] == []


async def test_confirm_modes(admin_client, model, trips) -> None:
    await admin_client.put(f"{URL}/settings", json={**SETTINGS, "confirm_mode": "always"})
    model.will([close(AB, 1)])
    assert (await say(admin_client, "khoá"))["actions"][0]["status"] == "pending"
    await admin_client.put(f"{URL}/settings", json={**SETTINGS, "confirm_mode": "never"})
    model.will([surcharge()])
    assert (await say(admin_client, "phụ thu"))["actions"][0]["status"] == "applied"


@pytest.fixture
def central(monkeypatch) -> None:
    """Bot B lies in the centre: early and late go in, back comes out."""
    monkeypatch.setattr(scope, "CENTRAL", {"botb": 1})


@pytest.mark.parametrize(
    ("start", "end", "way"),
    [
        ("Hà Nội", "Huế", "vao_trung"), ("Sapa", "Phong Nha", "vao_trung"),
        ("Huế", "Đà Nẵng", "vao_trung"), ("Hội An", "Huế", "ra_bac"),
        ("Phong Nha", "Ninh Bình", "ra_bac"), ("Hà Nội", "Sapa", ""),
    ],
)  # fmt: skip
def test_way_of_a_route(start, end, way) -> None:
    assert scope.way_of(start, end) == way


@pytest.mark.parametrize(
    ("text", "ways"),
    [
        ("hết sạch xe vào đà nẵng, hội an, phong nha, huế rồi", {"vao_trung"}),
        ("Tất cả chuyến vào miền trung nay hết vé rồi", {"vao_trung"}),
        ("Khoá hết các chuyến từ Sa Pa đến miền Trung", {"vao_trung"}),
        ("Chiều lên Hà Nội thì còn chỗ", {"ra_bac"}),
        ("chuyến về Hà Nội còn chỗ, chỉ những chuyến vào trung mới hết", {"vao_trung", "ra_bac"}),
        ("khoá cabin miền trung", set()),
        ("khoá vào ngày 30 tuyến Huế - Hà Nội", set()),
        ("khoá Hà Nội đi Huế và Huế đi Hà Nội", set()),
    ],
)
def test_ways_staff_wrote(text, ways) -> None:
    assert scope.mentioned_ways(text) == ways


async def test_only_the_direction_staff_named(admin_client, model, trips, central) -> None:
    both = ["* - Bot B", "Bot B - *"]
    model.will([close(both, 1)], [close(both, 1, direction="vao_trung")])
    action = (await say(admin_client, "mai hết xe vào miền trung rồi"))["actions"][0]
    assert "ngược lại (Bot B - Bot A)" in model.seen[1][-1]["content"]
    assert action["status"] == "applied"
    assert action["card"]["scope"] == "2 chuyến, 1 tuyến (chỉ chiều vào miền Trung)"
    assert {b[0] for b in await blocks()} == {trips["early"], trips["late"]}

    # A model that insists needs a person.
    model.will([close(both, 2)], [close(both, 2)])
    answer = await say(admin_client, "ngày kia hết xe vào miền trung")
    assert answer["actions"][0]["status"] == "pending"


async def test_older_closures_are_named(admin_client, model, trips, central) -> None:
    async with AsyncSessionLocal() as db:
        days = {"start_date": TODAY + timedelta(days=1), "end_date": TODAY + timedelta(days=2)}
        for name in ("early", "back"):
            db.add(TripBlock(trip_id=trips[name], block_type="sold_out", note="Lễ", **days))
        await db.commit()
    model.will([close(["*"], 1, direction="vao_trung")])
    action = (await say(admin_client, "hết xe vào miền trung mai"))["actions"][0]
    assert "Chiều ngược lại đang bị khoá sẵn" in action["card"]["warnings"][0]

    # Undo alone does not end a correction, and says what stays closed.
    undo = ("undo_last", {"last_step": False})
    model.will([undo], [("trip_status", {"routes": AB, "date": day(1)})], "Còn khoá từ trước.")
    await say(admin_client, "sao vẫn khoá")
    assert "Vẫn còn khoá từ trước, không thuộc lệnh này: 1 chuyến" in model.seen[-2][-1]["content"]
    status = model.seen[-1][-1]["content"]
    assert "ghi chú “Lễ”, khoá ở trang quản trị, không qua trợ lý" in status


async def test_a_cut_off_answer_is_never_run(admin_client, model, trips) -> None:
    fn = {"name": "close_trips", "arguments": json.dumps(close(AB, 1)[1])}
    cut = LlmReply(text="", tool_calls=[{"id": "x", "type": "function", "function": fn}])
    cut.finish_reason = "length"
    model.will(cut, cut)
    answer = await say(admin_client, "khoá")
    assert answer["is_error"] and answer["actions"] == []
    assert await blocks() == []


async def test_a_list_sent_as_text(admin_client, model, trips) -> None:
    model.will([close(json.dumps(AB), 1)])
    assert (await say(admin_client, "khoá"))["actions"][0]["status"] == "applied"
    model.will([close('["Bot A - Bot B",', 2)], "Bạn nói lại giúp tôi.")  # cut off
    assert (await say(admin_client, "khoá"))["actions"] == []


async def test_look_ups(admin_client, model, trips) -> None:
    status = ("trip_status", {"routes": AB, "date": day(1)})
    model.will([close(AB, 1, times=["22:00"])], [status, ("list_rules", {})], "Còn chuyến 07:00.")
    await say(admin_client, "khoá 22h")
    answer = await say(admin_client, "còn chuyến nào?")
    assert answer["body"] == "Còn chuyến 07:00."
    assert [r["value"] for r in answer["tables"][0]["rows"]] == [
        "250.000đ, còn 20/20 chỗ", "300.000đ, đang khoá (hết vé)",
    ]  # fmt: skip
    assert answer["tables"][1]["rows"][0]["value"] == "Bot A - Bot B (22:00 Bot Cabin)"


async def test_openrouter_setup(admin_client, model, monkeypatch) -> None:
    key = "sk-or-v1-secret-abcd1234"
    res = await admin_client.put(
        f"{URL}/settings", json={**SETTINGS, "api_key": key, "model": "a/b", "fallback_model": "c/d"}
    )
    assert "secret" not in res.text
    assert (res.json()["key_source"], res.json()["key_hint"]) == ("saved", "1234")
    async with AsyncSessionLocal() as db:
        row = await setup.get_row(db)
        assert "secret" not in row.api_key_encrypted
        used = setup.model_settings(get_settings(), row)
    assert (used.openrouter_api_key, used.openrouter_model) == (key, "a/b")
    assert used.openrouter_fallback_models == "c/d"

    # Leaving the key out keeps it, an empty one removes it.
    res = await admin_client.put(f"{URL}/settings", json=SETTINGS)
    assert res.json()["key_source"] == "saved"
    res = await admin_client.put(f"{URL}/settings", json={**SETTINGS, "api_key": ""})
    assert res.json()["key_source"] == "env"
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "")
    assert "Chưa có khóa" in (await say(admin_client, "khoá"))["body"]
    assert model.seen == []


async def stream(client, text: str) -> list[dict]:
    res = await client.post(f"{URL}/chat/stream", json={"message": text})
    assert res.headers["content-type"].startswith("text/event-stream")
    return [json.loads(line[6:]) for line in res.text.split("\n\n") if line]


async def test_steps_are_streamed_and_kept(admin_client, model, trips) -> None:
    model.will([close(AB, 1, times=["22:00"], last_step=False)], "Đã khoá xong chuyến 22:00.")
    events = await stream(admin_client, "khoá 22h mai")
    assert events[0]["type"] == "start" and events[-1]["type"] == "done"
    assert [e["text"] for e in events if e["type"] == "thinking"][:2] == ["Để xem ", "nào"]
    assert [e["text"] for e in events if e["type"] == "text"] == ["Đã khoá xong chuyến 22:00."]

    # Each step is first seen running, and is sent again when it ends.
    shown = [(s["step"]["label"], s["step"]["status"]) for s in events if s["type"] == "step"]
    assert shown[0] == ("Đọc dữ liệu", "running")
    assert ("Khoá chuyến", "running") in shown and shown[-1] == ("Suy nghĩ tiếp", "done")

    answer = events[-1]["chat"]["messages"][-1]
    assert [(s["label"], s["note"]) for s in answer["steps"][1:]] == [
        ("Suy nghĩ", "1 việc"), ("Khoá chuyến", "Đã làm"), ("Suy nghĩ tiếp", "Trả lời"),
    ]  # fmt: skip
    lines = [line["text"] for line in answer["steps"][2]["lines"]]
    assert lines[0].startswith("Yêu cầu: tuyến Bot A - Bot B, giờ 22:00, ngày ")
    assert lines[1:2] + lines[-1:] == ["Tìm thấy 1 chuyến, 1 tuyến", "Đã ghi vào hệ thống"]
    assert answer["steps"][1]["thinking"] == "Để xem nào"
    assert answer["duration_ms"] >= 0 and answer["running"] is False
    again = (await admin_client.get(f"{URL}/chat")).json()
    assert again["messages"][-1]["steps"] == answer["steps"]


async def test_a_rejected_claim_is_never_streamed(admin_client, model, trips) -> None:
    model.will("Đã khoá rồi.", "Đã khoá rồi.")
    events = await stream(admin_client, "khoá")
    assert [e for e in events if e["type"] == "text"] == []
    steps = events[-1]["chat"]["messages"][-1]["steps"]
    assert [(s["status"], s["note"]) for s in steps[1:]] == [("error", "Làm lại")] * 2


async def test_a_closed_page_does_not_stop_the_work(admin_client, model, trips) -> None:
    from app.presentation.api.v1.admin import assistant as api

    release = asyncio.Event()
    answer = model.chat

    async def slow(messages, tools, on_delta=None):
        await release.wait()
        return await answer(messages, tools, on_delta)

    model.chat = slow
    model.will([close(AB, 1)])
    turn = api.turn_events(get_settings(), user_id=1, text="khoá", new_session=False)
    assert (await anext(turn))["type"] == "start"
    await turn.aclose()  # the browser is gone
    while not any(s["label"] == "Suy nghĩ" for s in (await last(admin_client))["steps"]):
        await asyncio.sleep(0.02)
    assert (await last(admin_client))["running"] is True
    release.set()
    await asyncio.gather(*api._turns)
    done = await last(admin_client)
    assert (done["running"], done["actions"][0]["status"]) == (False, "applied")


async def last(client) -> dict:
    return (await client.get(f"{URL}/chat")).json()["messages"][-1]


async def test_a_crash_is_reported_as_finished(admin_client, model, trips) -> None:
    model.will(RuntimeError("boom"))
    events = await stream(admin_client, "khoá")
    assert events[-1]["type"] == "error"
    answer = await last(admin_client)
    assert answer["is_error"] and not answer["running"]
    assert answer["steps"][-1]["status"] == "error"


async def test_daily_budget(admin_client, model, trips) -> None:
    await admin_client.put(f"{URL}/settings", json={**SETTINGS, "daily_budget_usd": 0.01})
    model.will(*["ừ"] * 11)
    for _ in range(10):
        await say(admin_client, "chào")
    assert "ngân sách" in (await say(admin_client, "chào"))["body"]
    assert len(model.seen) == 10


async def test_staff_only(admin_client) -> None:
    admin_client.cookies.clear()
    for method, path in (
        ("GET", "/chat"), ("POST", "/chat"), ("GET", "/settings"), ("PUT", "/settings"),
        ("GET", "/actions"), ("POST", "/actions/1/confirm"), ("POST", "/settings/test"),
    ):  # fmt: skip
        res = await admin_client.request(method, URL + path, json={"message": "x"})
        assert res.status_code == 401, path
