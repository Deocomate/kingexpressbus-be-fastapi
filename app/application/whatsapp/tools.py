"""What the model may look up or do. Everything it knows comes from here.

The customer's number is taken from WhatsApp, never from the model, so no
wording of a message can open somebody else's booking. No tool can confirm a
payment, cancel, refund or change a booking.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import payment_expiry
from app.application.catalog.trips import search_trips
from app.application.whatsapp.common import digits
from app.core.config import Settings
from app.infrastructure.mail.mail import prepare_mail_details
from app.infrastructure.payments import sepay
from app.infrastructure.persistence.models import Booking, Province, Route, RouteStop, Stop

MAX_DAYS_AHEAD = 365


def _tool(name: str, description: str, **params: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    k: {"type": "string", "description": v} for k, v in params.items()
                },
                "required": list(params),
                "additionalProperties": False,
            },
        },
    }


_FROM = "Departure city, e.g. Hanoi"
_TO = "Arrival city, e.g. Sapa"
TOOLS = [
    _tool("list_routes", "All bus routes with duration and distance, without prices."),
    _tool(
        "search_trips",
        "Departures, live prices and seats left for one route on one date.",
        origin=_FROM,
        destination=_TO,
        date="Travel date, YYYY-MM-DD",
    ),
    _tool(
        "get_route_stops",
        "Pickup and drop-off points of a route, and whether hotel pickup is offered.",
        origin=_FROM,
        destination=_TO,
    ),
    _tool(
        "get_my_bookings",
        "Bus tickets booked with the WhatsApp number of this customer, with payment "
        "status. Always call it before saying anything about a booking or payment.",
    ),
    _tool(
        "send_payment_qr",
        "Send the bank transfer QR code of one of this customer's unpaid bookings.",
        booking_code="Booking code returned by get_my_bookings",
    ),
    _tool(
        "handoff_to_staff",
        "Pass the chat to a human colleague. After this you stop answering.",
        reason="Short reason in Vietnamese for the staff, with what the customer needs",
    ),
]


@dataclass
class ToolState:
    """Facts gathered during one answer; the guard checks the text against it."""

    facts: list[str] = field(default_factory=list)
    unit_prices: set[int] = field(default_factory=set)
    has_paid_booking: bool = False
    has_cancelled_booking: bool = False
    booking_ids: dict[str, int] = field(default_factory=dict)
    images: dict[str, tuple[str, str]] = field(default_factory=dict)
    handoff_reason: str | None = None


def _key(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    plain = unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", plain.lower())


def phone_variants(wa_id: str) -> set[str]:
    """Digit strings under which a booking may hold this WhatsApp number."""
    d = digits(wa_id)
    if len(d) < 8:
        return set()
    out = {d, f"00{d}"}
    if d.startswith("84"):
        out |= {f"0{d[2:]}", f"840{d[2:]}"}
    # WhatsApp ids that differ from the phone number itself.
    if d.startswith("521") and len(d) == 13:
        out.add(f"52{d[3:]}")
    if d.startswith("55") and len(d) == 12:
        out.add(f"{d[:4]}9{d[4:]}")
    return out


class BotTools:
    def __init__(self, db: AsyncSession, settings: Settings, wa_id: str | None) -> None:
        self._db = db
        self._settings = settings
        self._wa_id = wa_id
        self._tz = payment_expiry._app_tz(settings)
        self.state = ToolState()

    def now(self) -> datetime:
        return datetime.now(self._tz)

    async def call(self, name: str, raw_args: Any) -> str:
        handlers = {
            "list_routes": self._list_routes,
            "search_trips": self._search_trips,
            "get_route_stops": self._route_stops,
            "get_my_bookings": self._my_bookings,
            "send_payment_qr": self._payment_qr,
            "handoff_to_staff": self._handoff,
        }
        try:
            args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else raw_args
        except ValueError:
            args = None
        handler = handlers.get(name)
        if handler is None or not isinstance(args, dict):
            result: dict[str, Any] = {"error": "Unknown tool or invalid arguments"}
        else:
            result = await handler({k: str(v) for k, v in args.items()})
        text = json.dumps(result, ensure_ascii=False)
        self.state.facts.append(text)
        return text

    def _route_url(self, lang: str, slug: str, day: date) -> str:
        base = self._settings.frontend_base_url.rstrip("/")
        return f"{base}/{lang}/tuyen-duong/{slug}?date={day.isoformat()}"

    async def _provinces(self, args: dict[str, str]) -> tuple[Province, Province] | dict:
        rows = (await self._db.scalars(select(Province))).all()
        by_key = {k: p for p in rows for k in (_key(p.name), _key(p.slug))}
        origin = by_key.get(_key(args.get("origin", "")))
        destination = by_key.get(_key(args.get("destination", "")))
        if origin is None or destination is None:
            return {
                "error": "City not served or not recognised",
                "cities": sorted(p.name for p in rows),
            }
        return origin, destination

    async def _list_routes(self, _: dict[str, str]) -> dict[str, Any]:
        rows = (await self._db.scalars(select(Route).order_by(Route.priority.desc()))).all()
        return {
            "routes": [
                {
                    "route": r.name,
                    "duration": r.duration,
                    "distance_km": r.distance_km,
                }
                for r in rows
            ],
            "note": "Prices depend on the trip and date: use search_trips.",
        }

    async def _search_trips(self, args: dict[str, str]) -> dict[str, Any]:
        try:
            day = date.fromisoformat(args.get("date", ""))
        except ValueError:
            return {"error": "date must be YYYY-MM-DD; ask the customer if unknown"}
        now = self.now()
        if not now.date() <= day <= now.date() + timedelta(days=MAX_DAYS_AHEAD):
            return {"error": f"Date is in the past or too far away; today is {now.date()}"}
        found = await self._provinces(args)
        if isinstance(found, dict):
            return found
        origin, destination = found
        trips = await search_trips(
            self._db,
            origin_province_id=origin.id,
            destination_province_id=destination.id,
            travel_date=day,
        )
        self.state.unit_prices |= {int(t["effective_price"]) for t in trips}
        cutoff = timedelta(minutes=self._settings.online_booking_cutoff_minutes)
        out = []
        for t in sorted(trips, key=lambda t: t["start_time"]):
            departed = day == now.date() and t["start_time"] <= now.time()
            leaves = datetime.combine(day, t["start_time"], tzinfo=now.tzinfo)
            closed = leaves - cutoff <= now
            seats = 0 if departed else int(t["available_seats"])
            out.append(
                {
                    "departure": t["start_time"].strftime("%H:%M"),
                    "arrival": t["end_time"].strftime("%H:%M"),
                    "bus_type": t["bus_model"] or t["bus_name"],
                    "price_vnd_per_person": int(t["effective_price"]),
                    "includes_holiday_surcharge": bool(t["has_surcharge"]),
                    "seats_left": seats,
                    "status": "departed"
                    if departed
                    else "not running"
                    if t["block_type"] == "off_day"
                    else "leaving soon, online booking closed; staff must check"
                    if closed and seats
                    else "available"
                    if seats
                    else "sold out",
                    "services": t["bus_services"],
                }
            )
        result: dict[str, Any] = {
            "route": f"{origin.name} - {destination.name}",
            "date": day.isoformat(),
            "weekday": day.strftime("%A"),
            "trips": out,
        }
        if trips:
            slug = trips[0]["route_slug"]
            result["booking_url"] = self._route_url("en", slug, day)
            result["booking_url_vietnamese"] = self._route_url("vi", slug, day)
        else:
            result["note"] = "No direct bus on this route"
        return result

    async def _route_stops(self, args: dict[str, str]) -> dict[str, Any]:
        found = await self._provinces(args)
        if isinstance(found, dict):
            return found
        origin, destination = found
        route = await self._db.scalar(
            select(Route)
            .where(
                Route.province_start_id == origin.id,
                Route.province_end_id == destination.id,
            )
            .order_by(Route.priority.desc())
            .limit(1)
        )
        if route is None:
            return {"error": "No direct bus on this route"}
        rows = (
            await self._db.execute(
                select(RouteStop.stop_type, Stop)
                .join(Stop, RouteStop.stop_id == Stop.id)
                .where(RouteStop.route_id == route.id)
                .order_by(RouteStop.priority.desc())
            )
        ).all()

        def points(kind: str) -> list[dict[str, Any]]:
            return [
                {"name": s.name, "address": s.address, "map": s.map_url}
                for stop_type, s in rows
                if stop_type in (kind, "both")
            ]

        return {
            "route": route.name,
            "pickup_points": points("pickup"),
            "dropoff_points": points("dropoff"),
            "hotel_pickup": "Offered in Hanoi Old Quarter only, chosen when booking"
            if route.available_hotel_pickup
            else "Not offered on this route",
        }

    async def _own_bookings(self) -> list[Booking]:
        variants = phone_variants(self._wa_id or "")
        if not variants:
            return []
        phone: Any = Booking.customer_phone
        for char in "+ -.()":
            phone = func.replace(phone, char, "")
        since = self.now().date() - timedelta(days=2)
        rows = await self._db.scalars(
            select(Booking)
            .where(
                Booking.deleted_at.is_(None),
                Booking.booking_date >= since,
                phone.in_(variants),
            )
            .order_by(Booking.booking_date, Booking.id)
            .limit(6)
            .execution_options(populate_existing=True)
        )
        return list(rows.all())

    async def _my_bookings(self, _: dict[str, str]) -> dict[str, Any]:
        if not self._wa_id:
            return {
                "bookings": [],
                "note": "WhatsApp hides this customer's number, so bookings cannot be "
                "matched. Hand over to staff if they ask about a booking.",
            }
        items = []
        for booking in await self._own_bookings():
            d = await prepare_mail_details(self._db, booking.id, self._settings)
            if d is None:
                continue
            paid = booking.payment_status == "paid"
            cancelled = booking.status == "cancelled"
            overdue = payment_expiry.is_payment_expired(booking) or (
                booking.status == "confirmed"
                and not paid
                and payment_expiry.is_overdue(booking, self._settings)
            )
            self.state.has_paid_booking |= paid and not cancelled
            self.state.has_cancelled_booking |= cancelled
            self.state.booking_ids[booking.booking_code] = booking.id
            deadline = payment_expiry.as_utc(
                payment_expiry.payment_deadline(booking, self._settings)
            )
            pickup = (
                await self._db.get(Stop, booking.pickup_stop_id)
                if booking.pickup_stop_id
                else None
            )
            items.append(
                {
                    "booking_code": booking.booking_code,
                    "customer_name": booking.customer_name,
                    "route": d["route_name"],
                    "date": booking.booking_date.isoformat(),
                    "weekday": booking.booking_date.strftime("%A"),
                    "pickup_time": d["pickup_time"],
                    "departure": d["start_time"],
                    "passengers": booking.ticket_count,
                    "bus_type": d["ticket_type"],
                    "pickup": d["pickup_info"],
                    "pickup_map": pickup.map_url if pickup else None,
                    "dropoff": d["dropoff_info"],
                    "total_vnd": int(booking.total_price),
                    "booking_status": booking.status,
                    "payment": "PAID" if paid else "NOT PAID",
                    "paid_vnd": int(booking.paid_amount or booking.total_price)
                    if paid
                    else None,
                    "payment_deadline": None
                    if paid or cancelled or deadline is None
                    else deadline.astimezone(self._tz).strftime("%H:%M %d/%m/%Y"),
                    "payment_deadline_passed": bool(overdue and not paid),
                }
            )
        result: dict[str, Any] = {"bookings": items}
        if not items:
            result["note"] = (
                "No upcoming booking under this WhatsApp number. It may be under another "
                "number: do not say whether a given code exists; hand over to staff."
            )
        return result

    async def _payment_qr(self, args: dict[str, str]) -> dict[str, Any]:
        code = args.get("booking_code", "").strip().upper()
        booking = next((b for b in await self._own_bookings() if b.booking_code == code), None)
        if booking is None:
            return {"error": "Not a booking of this WhatsApp number"}
        if payment_expiry.is_overdue(booking, self._settings):
            return {"error": "Payment deadline has passed; hand over to staff"}
        try:
            info = sepay.checkout_info(booking, self._settings)
        except PermissionError as exc:
            return {"error": f"{exc}. Hand over to staff so they can send the QR code"}
        self.state.images[code] = (
            info["qr_url"],
            f"{code} - {info['amount']:,} VND",
        )
        return {
            "result": "The QR image is sent right after your message",
            "amount_vnd": info["amount"],
            "transfer_note": info["transfer_content"],
        }

    async def _handoff(self, args: dict[str, str]) -> dict[str, Any]:
        self.state.handoff_reason = (args.get("reason") or "Khách cần nhân viên")[:480]
        return {"result": "Staff are notified. Tell the customer a colleague will reply here."}
