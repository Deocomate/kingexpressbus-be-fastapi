"""Issuing a ticket from a chat message, the same way as "Vé nhanh" in the admin.

Nothing is guessed silently: a trip or stop that does not match one to one comes
back as an error with the real choices, and a stop the staff did not name is
written on the card.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

import phonenumbers
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.assistant.scope import (
    BLOCK_NAMES,
    AssistantError,
    Catalog,
    Plan,
    TripRow,
    day_text,
    fold,
    money,
    select_trips,
)
from app.application.booking import booking_creation, booking_payment, booking_status
from app.application.booking.booking_shared import (
    COUNTED_STATUSES,
    BookingError,
    PriceChangedError,
    _utcnow,
)
from app.application.booking.booking_staff_note import update_staff_note
from app.application.booking.booking_tickets import sold_seats
from app.application.booking.booking_trash import trash_bookings
from app.application.booking.pricing import calculate_breakdown
from app.application.booking.trip_blocks import block_map
from app.application.catalog import hotel_pickup
from app.core.contact_validation import ContactError, normalize_whatsapp_phone
from app.infrastructure.persistence.models import Booking, Route, RouteStop, Stop, Trip

MAX_TICKETS = 50
OPTIONS_SHOWN = 12
# "The usual stop" is read from the bookings of this period.
USUAL_DAYS = 180
PAID_VIA = {
    "bank_transfer": "Đã chuyển khoản",
    "cash": "Đã thu tiền mặt",
    "partner_office": "Văn phòng khác thu hộ",
}


def _phone(value: Any, heard: str) -> str:
    """E.164. A digit the model got wrong would send the ticket to a stranger."""
    raw = str(value or "").strip()
    if not raw:
        raise AssistantError("Thiếu số WhatsApp của khách.")
    try:
        phone = normalize_whatsapp_phone(raw)
    except ContactError:
        raise AssistantError(
            f"Số “{raw}” không hợp lệ. Hỏi lại số, số nước ngoài cần mã quốc gia (VD +44…)."
        ) from None
    if str(phonenumbers.parse(phone).national_number) not in re.sub(r"\D", "", heard):
        raise AssistantError(f"Số {raw} không có trong tin nhắn. Chép đúng số nhân viên viết.")
    return phone


def _lines(value: Any) -> list[tuple[str, int]]:
    """[(bus words, quantity)]; one ticket of any type when nothing was said."""
    out = []
    for item in value if isinstance(value, list) else []:
        item = item if isinstance(item, dict) else {"bus": item}
        try:
            quantity = int(item.get("quantity") or 1)
        except (TypeError, ValueError):
            quantity = 0
        if not 1 <= quantity <= MAX_TICKETS:
            raise AssistantError(f"Số vé phải từ 1 đến {MAX_TICKETS}.")
        out.append((str(item.get("bus") or "").strip(), quantity))
    return out or [("", 1)]


async def _seats_left(db: AsyncSession, trips: list[TripRow], day: date) -> dict[int, int]:
    """Free seats per trip, whether or not it is closed for sale."""
    ids = [t.id for t in trips]
    sold = sold_seats()
    booked = {
        i: int(q)
        for i, q in await db.execute(
            select(sold.c.trip_id, func.sum(sold.c.quantity))
            .where(sold.c.trip_id.in_(ids), sold.c.booking_date == day)
            .group_by(sold.c.trip_id)
        )
    }
    return {t.id: max(0, t.seats - booked.get(t.id, 0)) for t in trips}


async def _find_trip(
    db: AsyncSession, catalog: Catalog, args: dict[str, Any], bus: str, quantity: int, day: date
) -> tuple[TripRow, str | None]:
    """The trip, and the kind of block if it is closed for sale that day."""
    route = str(args.get("route") or "").strip()
    if "*" in route:
        raise AssistantError("Vé cần đúng một tuyến, viết dạng “Điểm đi - Điểm đến”.")
    found = select_trips(
        catalog, {"routes": [route] if route else [], "times": args.get("time"), "bus": bus}
    ).trips
    kinds = list(dict.fromkeys((t.route, t.start, t.bus) for t in found))
    if len(kinds) > 1:
        options = "; ".join(f"{start:%H:%M} {name}" for _, start, name in kinds[:OPTIONS_SHOWN])
        more = f"; và {len(kinds) - OPTIONS_SHOWN} chuyến khác" * (len(kinds) > OPTIONS_SHOWN)
        raise AssistantError(
            f"Có {len(kinds)} chuyến khớp trên tuyến {kinds[0][0]}: {options}{more}. "
            "Hỏi nhân viên giờ và loại xe."
        )
    # The same trip entered twice: take the one that is open, then with more room.
    left = await _seats_left(db, found, day)
    closed = await block_map(db, [t.id for t in found], day)
    trip = max(found, key=lambda t: (left[t.id] >= quantity, t.id not in closed, left[t.id]))
    if left[trip.id] < quantity:
        raise AssistantError(
            f"Chuyến {trip.start:%H:%M} {trip.bus} {trip.route}, {day_text(day)} "
            f"chỉ còn {left[trip.id]} chỗ, cần {quantity}."
        )
    return trip, closed[trip.id].block_type if trip.id in closed else None


async def _stop(
    db: AsyncSession, trip: TripRow, kind: str, asked: Any
) -> tuple[int, str, str | None]:
    """(stop id, name, warning when the staff did not name it). kind: pickup | dropoff"""
    label = "Điểm đón" if kind == "pickup" else "Điểm trả"
    rows = (
        await db.execute(
            select(Stop.id, Stop.name, Stop.address)
            .join(RouteStop, RouteStop.stop_id == Stop.id)
            .where(RouteStop.route_id == trip.route_id, RouteStop.stop_type.in_([kind, "both"]))
            .order_by(RouteStop.priority.desc(), RouteStop.id)
        )
    ).all()
    if not rows:
        raise AssistantError(f"Tuyến {trip.route} chưa có {label.lower()}. Thêm ở mục Tuyến đường.")
    names = {int(i): name.strip() for i, name, _ in rows}
    choices = f"Các {label.lower()}: {'; '.join(names.values())}."
    if asked := str(asked or "").strip():
        words = set(fold(asked).split())
        exact = [i for i, name in names.items() if fold(name) == fold(asked)]
        hits = exact or list(
            dict.fromkeys(
                int(i) for i, name, address in rows
                if words and words <= set(fold(f"{name} {address or ''}").split())
            )
        )  # fmt: skip
        if len(hits) != 1:
            why = f"có {len(hits)} nơi khớp" if hits else "không có trên tuyến này"
            raise AssistantError(f"{label} “{asked}” {why}. {choices}")
        return hits[0], names[hits[0]], None
    if len(names) == 1:
        return next(iter(names)), next(iter(names.values())), None
    column = Booking.pickup_stop_id if kind == "pickup" else Booking.dropoff_stop_id
    usual = await db.scalar(
        select(column)
        .join(Trip, Trip.id == Booking.trip_id)
        .where(
            Trip.route_id == trip.route_id,
            column.in_(names),
            Booking.status.in_(COUNTED_STATUSES),
            Booking.created_at >= _utcnow() - timedelta(days=USUAL_DAYS),
        )
        .group_by(column)
        .order_by(func.count().desc(), column)
        .limit(1)
    )
    if usual is None:
        raise AssistantError(f"Chưa rõ {label.lower()}. {choices} Hỏi nhân viên chọn nơi nào.")
    name = names[int(usual)]
    return int(usual), name, f"Bạn chưa nói {label.lower()}, tôi lấy nơi khách hay chọn: {name}."


async def _pickup(
    db: AsyncSession, trip: TripRow, args: dict[str, Any]
) -> tuple[int | None, str | None, str, str | None]:
    """(stop id, hotel address, text for the card, warning)"""
    hotel = str(args.get("hotel") or "").strip()
    if not hotel:
        stop_id, name, warning = await _stop(db, trip, "pickup", args.get("pickup"))
        return stop_id, None, name, warning
    offered = await db.scalar(
        select(Route.available_hotel_pickup).where(Route.id == trip.route_id)
    )
    if not await hotel_pickup.allowed_for(db, trip.start_id, bool(offered)):
        raise AssistantError(f"Tuyến {trip.route} không đón tại khách sạn. Hỏi điểm đón khác.")
    return None, hotel, f"Khách sạn {hotel}", None


def _paid(args: dict[str, Any], total: int) -> tuple[str | None, int | None, list[str]]:
    """(paid_via, amount, warnings); None while the money is not collected."""
    via = str(args.get("paid") or "unpaid").strip()
    if via not in PAID_VIA:
        return None, None, []
    try:
        amount = int(float(str(args.get("paid_amount") or 0).replace(",", "")))
    except ValueError:
        raise AssistantError("paid_amount phải là số, ví dụ 580000.") from None
    if amount < 0:
        raise AssistantError("Số tiền đã thu không hợp lệ.")
    if not amount or amount == total:
        return via, total, []
    return via, amount, [f"Số tiền đã thu {money(amount)} khác giá vé {money(total)}."]


def _kind_text(trip: TripRow, quantity: int) -> str:
    double = re.search(r"\b(double|doi)\b", fold(trip.bus))
    return f"{quantity} × {trip.bus}" + (f" ({quantity * 2} khách)" if double else "")


async def plan_ticket(
    db: AsyncSession, catalog: Catalog, args: dict[str, Any], day: date, now: datetime, heard: str
) -> Plan:
    """`heard`: what the staff wrote in this chat, `now`: local time."""
    name = " ".join(str(args.get("name") or "").split())
    if not name:
        raise AssistantError("Thiếu tên khách.")
    phone = _phone(args.get("phone"), heard)

    wanted: dict[int, int] = {}
    trips: dict[int, TripRow] = {}
    closed: list[str] = []
    for bus, quantity in _lines(args.get("tickets")):
        trip, block = await _find_trip(db, catalog, args, bus, quantity, day)
        trips[trip.id] = trip
        if block:
            closed.append(f"{trip.start:%H:%M} {trip.bus} đang khoá ({BLOCK_NAMES.get(block, block)})")
        wanted[trip.id] = wanted.get(trip.id, 0) + quantity
    main, *others = trips.values()
    if any(t.start != main.start or "cabin" not in fold(f"{t.bus} {main.bus}") for t in others):
        raise AssistantError("Chỉ ghép được cabin đơn và cabin đôi cùng giờ. Xuất vé riêng.")

    total = 0
    for t in trips.values():
        price = await calculate_breakdown(
            db, route_id=t.route_id, trip_id=t.id, base_unit_price=t.price, travel_date=day
        )
        total += int(price["final_unit_price"]) * wanted[t.id]
    pickup_id, hotel, pickup, pickup_warning = await _pickup(db, main, args)
    dropoff_id, dropoff, dropoff_warning = await _stop(db, main, "dropoff", args.get("dropoff"))
    via, amount, warnings = _paid(args, total)
    warnings = [w for w in (pickup_warning, dropoff_warning) if w] + warnings

    twins = await db.scalars(
        select(Booking.booking_code)
        .join(Trip, Trip.id == Booking.trip_id)
        .where(
            Booking.customer_phone == phone,
            Booking.booking_date == day,
            Trip.route_id == main.route_id,
            Booking.status.in_(COUNTED_STATUSES),
        )
    )
    if twin := ", ".join(twins):
        warnings.insert(0, f"Số này đã có vé {twin} cùng tuyến, cùng ngày.")
    if closed:
        warnings.insert(0, f"Chuyến {', '.join(closed)}. Xác nhận nếu vẫn muốn xuất vé.")
    left_already = day == now.date() and main.start <= now.time()
    if left_already:
        warnings.insert(0, f"Chuyến {main.start:%H:%M} hôm nay đã chạy.")

    note = str(args.get("note") or "").strip()
    staff_note = str(args.get("staff_note") or "").strip()[:1000]
    kinds = " + ".join(_kind_text(t, wanted[t.id]) for t in trips.values())
    payment = f"{PAID_VIA[via]} {money(amount or 0)}" if via else "Chưa thu tiền"
    rows = [
        ("Khách", name),
        ("WhatsApp", phone),
        ("Vé", kinds),
        ("Đón", pickup),
        ("Trả", dropoff),
        ("Tổng tiền", money(total)),
        ("Thanh toán", payment),
        ("Ghi chú trên vé", note),
        ("Ghi chú nội bộ", staff_note),
    ]
    when = f"{main.start:%H:%M}, {day_text(day)}"
    return Plan(
        kind="ticket",
        summary=f"Vé {name} ({phone}), {main.route} {when}, {kinds}, {payment.lower()}",
        payload={
            "trip_id": main.id,
            "date": day.isoformat(),
            "quantity": wanted[main.id],
            "extras": {str(t.id): wanted[t.id] for t in others},
            "name": name,
            "phone": phone,
            "pickup_stop_id": pickup_id,
            "hotel": hotel,
            "dropoff_stop_id": dropoff_id,
            "total": total,
            "allow_blocked": bool(closed),
            "paid_via": via,
            "paid_amount": amount,
            "note": note or None,
            "staff_note": staff_note or None,
        },
        card={
            "title": "Xuất vé",
            "when": when,
            "scope": main.route,
            "rows": [{"label": label, "value": value} for label, value in rows if value],
            "more": 0,
            "warnings": warnings,
        },
        big=bool(twin) or bool(closed) or left_already,
    )


async def apply_ticket(db: AsyncSession, p: dict[str, Any]) -> dict[str, Any]:
    """Booked, confirmed and paid together; no email, staff send the ticket."""
    try:
        booking = await booking_creation.create_booking(
            db,
            trip_id=p["trip_id"],
            booking_date=date.fromisoformat(p["date"]),
            quantity=p["quantity"],
            customer_name=p["name"],
            customer_phone=p["phone"],
            customer_email=None,
            dropoff_stop_id=p["dropoff_stop_id"],
            total_price=p["total"],
            payment_method="cash_on_pickup",
            pickup_stop_id=p["pickup_stop_id"],
            is_hotel_pickup=bool(p["hotel"]),
            hotel_pickup_address=p["hotel"],
            notes_text=p["note"],
            extra_tickets={int(i): q for i, q in p["extras"].items()},
            allow_blocked=p.get("allow_blocked", False),
            allow_departed=True,
        )
        await booking_status.update_booking_status(db, booking.id, "confirmed")
        if p["paid_via"]:
            await booking_payment.update_booking_payment(
                db,
                booking.id,
                payment_status="paid",
                paid_amount=p["paid_amount"],
                paid_via=p["paid_via"],
            )
        if p["staff_note"]:
            await update_staff_note(db, booking.id, staff_note=p["staff_note"])
    except PriceChangedError as exc:
        raise AssistantError("Giá vé vừa thay đổi, chưa tạo vé. Hãy nhắn lại.") from exc
    except BookingError as exc:
        raise AssistantError(f"Không tạo được vé: {exc.message}") from exc
    return {
        "booking_id": booking.id,
        "code": booking.booking_code,
        "payment_status": booking.payment_status,
    }


async def undo_ticket(db: AsyncSession, data: dict[str, Any]) -> None:
    """To the trash, from where staff can still bring it back."""
    booking = await db.scalar(
        select(Booking)
        .where(Booking.id == data["booking_id"])
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if booking is None or booking.deleted_at is not None:
        raise AssistantError(f"Vé {data['code']} đã được xoá trước đó.")
    if booking.status != "confirmed" or booking.payment_status != data["payment_status"]:
        raise AssistantError(
            f"Vé {data['code']} đã đổi trạng thái sau khi xuất. Xử lý ở trang Đặt vé."
        )
    await trash_bookings(db, [booking.id], deleted_by="Trợ lý")
