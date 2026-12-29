"""Builds the prompt staff paste into an AI chat with a screenshot.

Everything that can change (routes, prices, stops, closed dates, bank account,
house messages) is read from the database on each call.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.ai_prompt.rules import DEFAULT_HOUSE_RULES, RULES, USE_CASES
from app.application.booking import payment_expiry
from app.application.booking.booking_tickets import sold_seats
from app.core.config import Settings
from app.infrastructure.payments import sepay
from app.infrastructure.persistence.models import (
    AiPromptSettings,
    Bus,
    HolidaySurcharge,
    HolidaySurchargeRoute,
    HolidaySurchargeTrip,
    Hotel,
    HotelRoom,
    MessageTemplate,
    Route,
    RouteStop,
    Stop,
    Tour,
    Trip,
    TripBlock,
    WebProfile,
)

SEATS_DAYS = 14
FEW_SEATS = 4
BLOCK_DAYS = 180
_SAMPLE_CODE = "WEB12345678"
_SAMPLE_AMOUNT = 580000


def _vnd(amount: int) -> str:
    return f"{int(amount):,} VND"


def _day(value: date) -> str:
    return f"{value:%a} {value.day} {value:%b %Y}"


def _period(start: date, end: date) -> str:
    return _day(start) if start == end else f"{_day(start)} to {_day(end)}"


def _minutes(duration: str | None) -> int | None:
    """'6h - 7h 30m' -> 360, '04:30:00' -> 270."""
    text = duration or ""
    if m := re.match(r"\s*(\d{1,2}):(\d{2})", text):
        return int(m[1]) * 60 + int(m[2])
    if m := re.match(r"\s*(\d+)\s*h(?:\s*(\d+)\s*m)?", text):
        return int(m[1]) * 60 + int(m[2] or 0)
    return None


def _duration(duration: str | None) -> str:
    if duration and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", duration.strip()):
        hours, rest = divmod(_minutes(duration) or 0, 60)
        return f"{hours}h {rest:02d}m" if rest else f"{hours}h"
    return duration or "ask staff"


def _leg(start: time, end: time, duration: str | None) -> str:
    """'22:00→05:30(+1)'; the day count matters on 20-hour routes."""
    first = start.hour * 60 + start.minute
    ride = (end.hour * 60 + end.minute - first) % 1440
    usual = _minutes(duration)
    if usual is not None and abs(ride + 1440 - usual) < abs(ride - usual):
        ride += 1440
    days = (first + ride) // 1440
    return f"{start:%H:%M}→{end:%H:%M}" + (f"(+{days})" if days else "")


def _is_double_cabin(bus: Bus) -> bool:
    return bool(re.search(r"cabin.*(double|đôi)", f"{bus.name} {bus.model_name or ''}", re.I))


def _bus_label(bus: Bus) -> str:
    return (bus.model_name or bus.name).strip()


async def _company(db: AsyncSession, settings: Settings) -> str:
    profile = await db.scalar(select(WebProfile).order_by(WebProfile.is_default.desc()).limit(1))
    site = settings.frontend_base_url.rstrip("/")
    lines = [f"- Website: {site}/en (Vietnamese: {site}/vi)"]
    if profile is not None:
        for label, value in (
            ("Main office", profile.address),
            ("Hotline, 24/7", profile.hotline or profile.phone),
            ("WhatsApp", profile.visible_whatsapp),
            ("Second WhatsApp", profile.visible_whatsapp_2),
            ("Email", profile.email),
            ("Zalo", profile.zalo_url),
            ("Facebook", profile.facebook_url),
        ):
            if value:
                lines.append(f"- {label}: {value}")
    return "# COMPANY\n" + "\n".join(lines)


async def _payment(db: AsyncSession, settings: Settings) -> str:
    s = settings
    profile = await db.scalar(select(WebProfile).order_by(WebProfile.is_default.desc()).limit(1))
    transfer = s.sepay_enabled and (profile is None or bool(profile.online_payment_enabled))
    out = ["# PAYMENT"]
    if transfer:
        memo = sepay.transfer_content(_SAMPLE_CODE, s)
        qr = sepay.qr_image_url(amount=_SAMPLE_AMOUNT, content=memo, settings=s)
        holder = s.sepay_account_name.strip()
        out += [
            "Ways to pay, in the order to offer them:",
            "1. *QR code* (Vietnamese bank transfer, VietQR). For foreigners: ask the hotel "
            "receptionist or a Vietnamese friend to scan it and pay them back, or use a "
            "traveller app: Moreta Pay (https://moretapay.com/supported-countries/vietnam) or "
            "PayMoji (https://www.paymoji.app). These apps need sign-up and an identity check, "
            "so start early.",
            "2. *At our office*, in cash.",
            "3. Bank transfer from abroad (Wise...) can take 1 working day or more: only when "
            "the trip is several days away and the staff agrees.",
            "Apple Pay, Google Pay, Alipay, WeChat Pay and bank cards cannot scan our QR code.",
            "",
            "Bank transfer details:",
            f"- Bank: {s.sepay_bank_name.strip()}",
            f"- Account number: {s.sepay_bank_account.strip()}",
            *([f"- Account holder: {holder}"] if holder else []),
            "- Amount: the exact total of the booking",
            f"- Transfer memo: for booking {_SAMPLE_CODE} it is exactly *{memo}*. The booking "
            "code alone is not enough: the system then cannot match the money. This overrides "
            "any house message below.",
            "- QR picture for the staff (put it in Lưu ý, not in the customer message). Replace "
            f"the amount {_SAMPLE_AMOUNT} and the booking code {_SAMPLE_CODE}, change nothing "
            f"else: {qr}",
            "- The system marks a booking as paid by itself only when the staff has confirmed "
            "it, its payment method is bank transfer, and amount and memo are exact. In every "
            "other case the staff checks the bank account and marks it by hand.",
            "- After paying, the customer sends a screenshot of the payment here.",
            "",
            "Payment deadline (bank transfer), counted from our confirmation email: "
            f"{s.payment_window_hours} hours, or {s.payment_window_hours_near} hours if the bus "
            f"leaves within {s.payment_near_departure_hours} hours. Confirmed outside "
            f"{s.payment_day_start_hour}:00-{s.payment_day_end_hour}:00: until the next "
            f"{s.payment_off_hours_deadline_hour}:00 noon. Always at least "
            f"{s.payment_cutoff_before_departure_minutes} minutes before departure. After that "
            "the system cancels the booking. If a screenshot shows the deadline, use that one.",
        ]
    else:
        out.append(
            "Bank transfer is switched off on the website. Customers pay in cash at our "
            "office. If they ask for a QR code, let the staff check."
        )
    out += [
        "",
        "Website booking steps: customer books and gets a code (WEB + 8 digits) → staff confirms "
        "that there is a seat → customer gets the payment email (check spam) → pays → gets the "
        "ticket.",
        f"Online booking closes {settings.online_booking_cutoff_minutes} minutes before "
        "departure. Later than that, let the staff check.",
    ]
    return "\n".join(out)


def _trip_labels(trips: list[tuple[Trip, Bus]], names: dict[int, str]) -> dict[int, str]:
    return {
        t.id: f"{names[t.route_id]} {t.start_time:%H:%M} {_bus_label(b)}"
        for t, b in trips
        if t.route_id in names
    }


async def _surcharges(
    db: AsyncSession, today: date, trips: list[tuple[Trip, Bus]], names: dict[int, str]
) -> list[str]:
    labels = _trip_labels(trips, names)
    rules = await db.scalars(
        select(HolidaySurcharge)
        .where(HolidaySurcharge.is_active.is_(True), HolidaySurcharge.end_date >= today)
        .order_by(HolidaySurcharge.start_date)
    )
    out = []
    for rule in rules.all():
        pivots = await db.scalars(
            select(HolidaySurchargeRoute).where(
                HolidaySurchargeRoute.holiday_surcharge_id == rule.id
            )
        )
        by_amount: dict[int, list[str]] = defaultdict(list)
        for p in pivots:
            if p.route_surcharge_amount and p.route_id in names:
                by_amount[int(p.route_surcharge_amount)].append(names[p.route_id])
        singles = await db.scalars(
            select(HolidaySurchargeTrip).where(
                HolidaySurchargeTrip.holiday_surcharge_id == rule.id
            )
        )
        for p in singles:
            if p.trip_surcharge_amount and p.trip_id in labels:
                by_amount[int(p.trip_surcharge_amount)].append(labels[p.trip_id])
        parts = []
        if rule.global_surcharge_amount:
            parts.append(f"+{_vnd(rule.global_surcharge_amount)} on every route")
        extra = "extra " if rule.global_surcharge_amount else ""
        parts += [f"{extra}+{_vnd(a)} on {', '.join(n)}" for a, n in sorted(by_amount.items())]
        if parts:
            out.append(
                f"- {rule.name}, {_period(rule.start_date, rule.end_date)}: "
                + "; ".join(parts)
                + " (per ticket)"
            )
    return out


async def _closures(
    db: AsyncSession, today: date, trips: list[tuple[Trip, Bus]], names: dict[int, str]
) -> list[str]:
    labels = _trip_labels(trips, names)
    blocks = await db.scalars(
        select(TripBlock)
        .where(
            TripBlock.end_date >= today,
            TripBlock.start_date <= today + timedelta(days=BLOCK_DAYS),
            or_(TripBlock.trip_id.is_(None), TripBlock.trip_id.in_(list(labels) or [0])),
        )
        .order_by(TripBlock.start_date, TripBlock.id)
    )
    grouped: dict[tuple[date, date, str], list[str]] = defaultdict(list)
    for b in blocks:
        kind = "NOT RUNNING" if b.block_type == "off_day" else "SOLD OUT"
        label = "ALL ROUTES" if b.trip_id is None else labels[b.trip_id]
        rows = grouped[(max(b.start_date, today), b.end_date, kind)]
        if label not in rows:
            rows.append(label)
    return [f"- {kind} {_period(a, z)}: {'; '.join(rows)}" for (a, z, kind), rows in grouped.items()]


async def _few_seats(
    db: AsyncSession, now: datetime, trips: list[tuple[Trip, Bus]], names: dict[int, str]
) -> list[str]:
    today = now.date()
    sold = sold_seats()
    booked = await db.execute(
        select(sold.c.trip_id, sold.c.booking_date, func.sum(sold.c.quantity))
        .where(
            sold.c.booking_date >= today,
            sold.c.booking_date <= today + timedelta(days=SEATS_DAYS),
        )
        .group_by(sold.c.trip_id, sold.c.booking_date)
        .order_by(sold.c.booking_date)
    )
    by_id = {t.id: (t, b) for t, b in trips if t.route_id in names}
    out = []
    for trip_id, day, quantity in booked:
        if trip_id not in by_id:
            continue
        trip, bus = by_id[trip_id]
        left = max(0, bus.seat_count - int(quantity))
        if left > FEW_SEATS or (day == today and trip.start_time <= now.time()):
            continue
        state = "SOLD OUT" if left == 0 else f"{left} left"
        out.append(
            f"- {_day(day)}, {names[trip.route_id]} {trip.start_time:%H:%M} "
            f"{_bus_label(bus)}: {state}"
        )
    return out


async def _catalog(db: AsyncSession, settings: Settings, now: datetime) -> list[str]:
    routes = (
        await db.scalars(select(Route).order_by(Route.priority.desc(), Route.id))
    ).all()
    trips = [
        (t, b)
        for t, b in (
            await db.execute(
                select(Trip, Bus)
                .join(Bus, Trip.bus_id == Bus.id)
                .where(Trip.is_active.is_(True))
                .order_by(Trip.start_time, Trip.end_time)
            )
        ).all()
    ]
    stops = (
        await db.execute(
            select(RouteStop, Stop)
            .join(Stop, RouteStop.stop_id == Stop.id)
            .order_by(RouteStop.priority.desc(), RouteStop.id)
        )
    ).all()

    # One line per bus type: what is on board.
    types: dict[str, str] = {}
    for _, bus in trips:
        services = ", ".join(s.name for s in sorted(bus.services, key=lambda s: -s.priority))
        price_for = "1 cabin for 2 people" if _is_double_cabin(bus) else "1 person"
        types.setdefault(
            _bus_label(bus), f"- {_bus_label(bus)} (1 ticket = {price_for}): {services or 'ask staff'}"
        )

    trips_of: dict[int, dict[tuple[str, int, bool], list[str]]] = defaultdict(dict)
    for trip, bus in trips:
        key = (_bus_label(bus), int(trip.price or 0), _is_double_cabin(bus))
        route = next((r for r in routes if r.id == trip.route_id), None)
        if route is None:
            continue
        legs = trips_of[route.id].setdefault(key, [])
        leg = _leg(trip.start_time, trip.end_time, route.duration)
        if leg not in legs:
            legs.append(leg)

    places: dict[str, str] = {}
    points: dict[int, dict[str, list[str]]] = defaultdict(lambda: {"pickup": [], "dropoff": []})
    for link, stop in stops:
        name = stop.name.strip()
        address = " ".join((stop.address or "").split())
        map_url = re.sub(r"[?&]g_st=[^&]*", "", stop.map_url or "")
        detail = [x for x in (address if address != name else "", map_url) if x]
        if len(places.get(name, "")) < len(" | ".join(detail)) or name not in places:
            places[name] = " | ".join(detail)
        for kind in ("pickup", "dropoff"):
            if link.stop_type in (kind, "both") and name not in points[link.route_id][kind]:
                points[link.route_id][kind].append(name)

    blocks = []
    names: dict[int, str] = {}
    for r in routes:
        if r.id not in trips_of:
            continue
        names[r.id] = r.name
        head = f"## {r.name}\n{_duration(r.duration)}"
        if r.distance_km:
            head += f", {r.distance_km} km"
        head += f" | link name: {r.slug}"
        if r.available_hotel_pickup:
            head += " | hotel pickup: Hanoi Old Quarter only"
        lines = [head]
        for (label, price, double), legs in sorted(trips_of[r.id].items(), key=lambda x: x[0][1]):
            unit = "per cabin (2 people)" if double else "per person"
            fare = f"{_vnd(price)} {unit}" if price else "price: ask staff"
            lines.append(f"- {label}, {fare}: {', '.join(legs)}")
        lines.append(f"- Pickup: {'; '.join(points[r.id]['pickup']) or 'ask staff'}")
        lines.append(f"- Drop-off: {'; '.join(points[r.id]['dropoff']) or 'ask staff'}")
        blocks.append("\n".join(lines))

    site = settings.frontend_base_url.rstrip("/")
    used = {n for p in points.values() for kind in p.values() for n in kind}
    surcharges = await _surcharges(db, now.date(), trips, names)
    closures = await _closures(db, now.date(), trips, names)
    few = await _few_seats(db, now, trips, names)
    none = "- None"
    return [
        "# BUS TYPES (names of services are in Vietnamese; translate them)\n"
        + "\n".join(types.values()),
        "# HOLIDAY SURCHARGES (add to the prices below)\n" + ("\n".join(surcharges) or none),
        "# CLOSED DATES\n" + ("\n".join(closures) or none),
        f"# NEARLY FULL IN THE NEXT {SEATS_DAYS} DAYS (when this prompt was copied)\n"
        + ("\n".join(few) or none)
        + "\nA trip that is not listed had more seats, but the staff still checks before "
        "confirming.",
        "# ROUTES, TIMES AND NORMAL PRICES\n"
        "Times are departure→arrival; (+1) means the next day. Arrival times are estimates.\n"
        f"Booking link: {site}/en/tuyen-duong/LINK-NAME?date=YYYY-MM-DD (for Vietnamese "
        "customers replace /en/ with /vi/).\n"
        "Only routes in this list exist. Each direction is its own route.\n\n"
        + "\n\n".join(blocks),
        "# PICKUP AND DROP-OFF POINTS (address | Google Maps)\n"
        "Send a map link only if it is listed here; otherwise the staff adds it.\n"
        + ("\n".join(f"- {n}" + (f": {d}" if d else "") for n, d in places.items() if n in used)
           or none),
    ]


async def _extras(db: AsyncSession, settings: Settings) -> str | None:
    site = settings.frontend_base_url.rstrip("/")
    lines = []
    tours = await db.scalars(
        select(Tour).where(Tour.is_active.is_(True)).order_by(Tour.priority.desc())
    )
    for t in tours:
        about = f": {t.short_description}" if t.short_description else ""
        lines.append(
            f"- Tour {t.name}, {t.duration_label or 'ask staff'}, {_vnd(t.base_price)} per "
            f"person{about} {site}/en/tour/{t.slug}"
        )
    hotels = await db.scalars(
        select(Hotel).where(Hotel.is_active.is_(True)).order_by(Hotel.priority.desc())
    )
    for h in hotels:
        rooms = await db.scalars(
            select(HotelRoom).where(HotelRoom.hotel_id == h.id, HotelRoom.is_active.is_(True))
        )
        listed = "; ".join(f"{r.name} {_vnd(r.sale_price or r.base_price)}/night" for r in rooms)
        lines.append(f"- Hotel {h.name}, {h.address}" + (f": {listed}" if listed else ""))
    return "# TOURS AND HOTELS\n" + "\n".join(lines) if lines else None


async def _house_messages(db: AsyncSession) -> str | None:
    rows = await db.scalars(
        select(MessageTemplate).order_by(MessageTemplate.priority.desc()).limit(20)
    )
    texts = [f'<message name="{t.title}">\n{t.content}\n</message>' for t in rows]
    if not texts:
        return None
    return (
        "# HOUSE MESSAGES\nReady messages of our staff. Use their steps and tone for booking and "
        "payment messages, shortened to what this customer needs. Fill every [bracket] from the "
        "screenshot; leave out a line you have no data for.\n" + "\n".join(texts)
    )


async def get_house_rules(db: AsyncSession) -> str:
    row = await db.get(AiPromptSettings, 1)
    return row.house_rules if row is not None else DEFAULT_HOUSE_RULES


async def build_prompt(db: AsyncSession, settings: Settings) -> tuple[str, datetime]:
    """The full prompt and the local time its data was read."""
    now = datetime.now(payment_expiry._app_tz(settings))
    house = (await get_house_rules(db)).strip()
    parts = [
        RULES.strip(),
        USE_CASES.strip(),
        f"# NOW\nThis prompt was copied on {now:%A} {now.day} {now:%B %Y} at {now:%H:%M}, "
        "Vietnam time. All times are Vietnam time.",
        "# HOUSE RULES (written by the manager, in Vietnamese)\n" + (house or "- None"),
        await _company(db, settings),
        await _payment(db, settings),
        *await _catalog(db, settings, now),
        await _extras(db, settings),
        await _house_messages(db),
        "# REMINDER\nAnswer with the message in a code block, then **Lưu ý:** in Vietnamese. "
        "Short, polite, simple English. Only facts from above. Never confirm seats or payments "
        "that the staff has not confirmed.",
    ]
    return "\n\n".join(p for p in parts if p), now
