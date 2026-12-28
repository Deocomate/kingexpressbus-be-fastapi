"""Tickets issued by the staff assistant, with a scripted model."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import time

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update

from app.application.assistant.scope import fold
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
from tests import test_admin_assistant as chat
from tests.test_admin_assistant import URL, day, say

model = chat.model  # the scripted model fixture
BOOKINGS = "/api/v1/admin/bookings"
SAID = "Xuất vé cho John Smith +44 7911 123456, 22h Tik A đi Tik B ngày mai, 1 cabin đôi, đã ck"


@pytest_asyncio.fixture(scope="module")
async def shop() -> AsyncIterator[dict]:
    """Tik A - Tik B: double and single cabin at 22:00, double at 07:00; two pickups."""
    async with AsyncSessionLocal() as db:
        kind = DistrictType(name="Tik")
        a = Province(name="Tik A", slug="tik-a", priority=0)
        b = Province(name="Tik B", slug="tik-b", priority=0)
        double = Bus(name="Tik cabin double", model_name="Cabin", seat_count=3, priority=0)
        single = Bus(name="Tik cabin single", model_name="Cabin", seat_count=3, priority=0)
        db.add_all([kind, a, b, double, single])
        await db.flush()
        da = District(province_id=a.id, district_type_id=kind.id, name="DA", slug="tik-da")
        dz = District(province_id=b.id, district_type_id=kind.id, name="DB", slug="tik-db")
        route = Route(
            name="Tik A - Tik B", slug="tik-ab", province_start_id=a.id, province_end_id=b.id
        )
        db.add_all([da, dz, route])
        await db.flush()
        office = Stop(district_id=da.id, name="210 Trần Quang Khải", address="Tik A")
        airport = Stop(district_id=da.id, name="Sân bay Nội Bài", address="Tik A")
        end = Stop(district_id=dz.id, name="458 Điện Biên Phủ", address="Tik B")
        trips = {
            name: Trip(bus_id=bus.id, route_id=route.id, start_time=time(h), end_time=time(5), price=p)
            for name, bus, h, p in (
                ("double", double, 22, 580_000), ("single", single, 22, 380_000), ("early", double, 7, 560_000)
            )
        }  # fmt: skip
        db.add_all([office, airport, end, *trips.values()])
        await db.flush()
        db.add_all(
            RouteStop(route_id=route.id, stop_id=s.id, stop_type=t, priority=p)
            for s, t, p in ((office, "pickup", 0), (airport, "pickup", 2), (end, "dropoff", 1))
        )
        await db.commit()
        yield {
            **{name: t.id for name, t in trips.items()},
            "office": office.id, "airport": airport.id, "end": end.id,
        }  # fmt: skip


@pytest_asyncio.fixture(autouse=True)
async def no_bookings(shop) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Booking))
        await db.commit()


def issue(**extra) -> tuple[str, dict]:
    return "issue_ticket", {
        "name": "John Smith",
        "phone": "+44 7911 123456",
        "route": "Tik A - Tik B",
        "date": day(1),
        "time": "22:00",
        "tickets": [{"bus": "double", "quantity": 1}],
        "pickup": "trần quang khải",
        "paid": "bank_transfer",
        "last_step": True,
        **extra,
    }


def rows(action: dict) -> dict[str, str]:
    return {r["label"]: r["value"] for r in action["card"]["rows"]}


async def told(model) -> str:
    """The last tool result the model was given."""
    return model.seen[-1][-1]["content"]


async def test_one_message_makes_a_ticket_ready_to_send(admin_client, model, shop) -> None:
    model.will([issue()])
    answer = await say(admin_client, SAID)
    assert len(model.seen) == 1
    action = answer["actions"][0]
    assert (action["kind"], action["status"], action["card"]["warnings"]) == (
        "ticket", "applied", [],
    )  # fmt: skip
    assert rows(action)["Vé"] == "1 × Tik cabin double (2 khách)"
    assert rows(action)["Thanh toán"] == "Đã chuyển khoản 580.000đ"

    ticket = (await admin_client.get(f"{BOOKINGS}/{action['booking_id']}")).json()
    assert ticket["booking_code"] in action["summary"]
    assert (ticket["status"], ticket["payment_status"], ticket["paid_via"]) == (
        "confirmed", "paid", "bank_transfer",
    )  # fmt: skip
    assert (ticket["customer_name"], ticket["customer_phone"]) == ("John Smith", "+447911123456")
    assert (ticket["trip_id"], ticket["booking_date"]) == (shop["double"], day(1))
    assert (ticket["pickup_stop_id"], ticket["dropoff_stop_id"]) == (shop["office"], shop["end"])


async def test_undo_moves_it_to_the_trash_once(admin_client, model, shop) -> None:
    model.will([issue()])
    action = (await say(admin_client, SAID))["actions"][0]
    undo = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert (undo.json()["status"], undo.json()["booking_id"]) == ("undone", None)
    ticket = (await admin_client.get(f"{BOOKINGS}/{action['booking_id']}")).json()
    assert (ticket["status"], ticket["deleted_by"]) == ("cancelled", "Trợ lý")


async def test_undo_keeps_a_ticket_that_moved_on(admin_client, model, shop) -> None:
    model.will([issue(paid="unpaid")])
    action = (await say(admin_client, SAID))["actions"][0]
    await admin_client.patch(
        f"{BOOKINGS}/{action['booking_id']}/payment", json={"payment_status": "paid"}
    )
    undo = await admin_client.post(f"{URL}/actions/{action['id']}/undo")
    assert undo.status_code == 409


async def test_correction_in_one_reply(admin_client, model, shop) -> None:
    model.will([issue()], [("undo_last", {}), issue(name="Jon Smith")])
    await say(admin_client, SAID)
    answer = await say(admin_client, "sai tên rồi, Jon Smith")
    # The first one is in the trash, so the new one is not a duplicate.
    assert [a["status"] for a in answer["actions"]] == ["applied"]
    found = (await admin_client.get(BOOKINGS, params={"page_size": 10})).json()["items"]
    assert [b["customer_name"] for b in found] == ["Jon Smith"]


async def test_same_customer_twice_needs_a_click(admin_client, model, shop) -> None:
    model.will([issue()], [issue()])
    await say(admin_client, SAID)
    action = (await say(admin_client, SAID))["actions"][0]
    assert (action["status"], action["booking_id"]) == ("pending", None)
    assert "đã có vé WEB" in action["card"]["warnings"][0]
    done = await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
    assert done.json()["status"] == "applied"
    assert done.json()["booking_id"] and "mã WEB" in done.json()["summary"]


async def test_mixed_cabins_and_hotel_free_text(admin_client, model, shop) -> None:
    both = [{"bus": "double", "quantity": 2}, {"bus": "single", "quantity": 1}]
    model.will([issue(tickets=both, paid="unpaid", staff_note="Cọc 200k", note="2 vali to")])
    action = (await say(admin_client, SAID))["actions"][0]
    assert rows(action)["Tổng tiền"] == "1.540.000đ"
    ticket = (await admin_client.get(f"{BOOKINGS}/{action['booking_id']}")).json()
    assert [(t["trip_id"], t["quantity"]) for t in ticket["extra_tickets"]] == [(shop["single"], 1)]
    assert (ticket["payment_status"], ticket["staff_note"]) == ("unpaid", "Cọc 200k")
    assert "2 vali to" in ticket["notes"]


async def test_a_special_price_is_written_on_the_card(admin_client, model, shop) -> None:
    model.will([issue(paid="cash", paid_amount=500_000)])
    action = (await say(admin_client, SAID))["actions"][0]
    assert action["card"]["warnings"] == ["Số tiền đã thu 500.000đ khác giá vé 580.000đ."]


async def test_usual_stop_is_used_only_when_there_is_one(admin_client, model, shop) -> None:
    model.will([issue(pickup="")], "Khách đón ở đâu?")
    answer = await say(admin_client, SAID)
    assert (answer["actions"], answer["body"]) == ([], "Khách đón ở đâu?")
    assert "Chưa rõ điểm đón" in await told(model)

    model.will([issue(pickup="nội bài")], [issue(pickup="", date=day(2))])
    await say(admin_client, SAID)
    action = (await say(admin_client, SAID.replace("ngày mai", "")))["actions"][0]
    assert rows(action)["Đón"] == "Sân bay Nội Bài"
    assert action["status"] == "applied"
    assert action["card"]["warnings"] == [
        "Bạn chưa nói điểm đón, tôi lấy nơi khách hay chọn: Sân bay Nội Bài."
    ]


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ({"phone": "+44 7911 123457"}, "khong co trong tin nhan"),
        ({"phone": "12"}, "khong hop le"),
        ({"name": " "}, "thieu ten khach"),
        ({"time": None, "tickets": [{"quantity": 1}]}, "co 3 chuyen khop"),
        ({"time": "21:00"}, "khong co chuyen luc 21 00"),
        ({"tickets": [{"bus": "double", "quantity": 4}]}, "chi con 3 cho can 4"),
        ({"pickup": "bến xe"}, "diem don ben xe khong co tren tuyen nay"),
        ({"hotel": "Hanoi Pearl"}, "khong don tai khach san"),
        ({"route": "Tik A - *"}, "dung mot tuyen"),
        ({"date": f"{day(1)}..{day(3)}"}, "dung mot ngay di"),
        ({"date": day(5)}, "nhan vien noi ngay"),
    ],
)
async def test_nothing_is_guessed(admin_client, model, shop, args, error) -> None:
    model.will([issue(**args)], "Bạn xem lại giúp tôi.")
    answer = await say(admin_client, SAID)
    assert answer["actions"] == []
    assert error in fold(await told(model))


async def test_closed_trip_is_sold_after_a_click(admin_client, model, shop) -> None:
    async with AsyncSessionLocal() as db:
        db.add(TripBlock(trip_id=shop["double"], block_type="sold_out",
                         **dict.fromkeys(("start_date", "end_date"), _date(1))))  # fmt: skip
        await db.commit()
    model.will([issue()])
    action = (await say(admin_client, SAID))["actions"][0]
    assert action["status"] == "pending"
    assert "22:00 Tik cabin double đang khoá (hết vé)" in action["card"]["warnings"][0]
    done = await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
    assert (done.json()["status"], bool(done.json()["booking_id"])) == ("applied", True)


async def test_a_customer_called_mai_is_not_tomorrow(admin_client, model, shop) -> None:
    model.will([issue(name="Mai", phone="0912345678", date=day(3))])
    answer = await say(admin_client, "Vé 22h Tik A - Tik B thứ này cho chị Mai 0912 345 678")
    assert answer["actions"][0]["status"] == "applied"


async def test_price_change_before_the_click(admin_client, model, shop) -> None:
    model.will([issue()], [issue()])
    await say(admin_client, SAID)
    action = (await say(admin_client, SAID))["actions"][0]
    async with AsyncSessionLocal() as db:
        await db.execute(update(Trip).where(Trip.id == shop["double"]).values(price=600_000))
        await db.commit()
    try:
        res = await admin_client.post(f"{URL}/actions/{action['id']}/confirm")
        assert res.status_code == 409 and "Giá vé vừa thay đổi" in res.text
        async with AsyncSessionLocal() as db:
            assert len((await db.scalars(select(Booking.id))).all()) == 1
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(update(Trip).where(Trip.id == shop["double"]).values(price=580_000))
            await db.commit()


def _date(n: int):
    from datetime import date

    return date.fromisoformat(day(n))
