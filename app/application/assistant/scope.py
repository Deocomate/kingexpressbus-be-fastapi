"""Turns the model's short arguments into exact trips and dates.

The model never sees the full trip list. It names cities, times and bus types;
anything that does not match one to one comes back as an error that lists the
real choices, so a wrong guess cannot change another trip.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import Bus, Province, Route, Trip

MAX_DAYS_AHEAD = 400
BLOCK_NAMES = {"sold_out": "hết vé", "off_day": "nghỉ chạy"}
# Central cities from north to south. A trip between two of them has a direction
# too: Hội An - Huế is a stop of the bus to Hà Nội, not a bus into the centre.
CENTRAL = {"phongnha": 1, "hue": 2, "danang": 3, "hoian": 4}
WAYS = {"vao_trung": "vào miền Trung", "ra_bac": "ra Bắc"}
_WEEKDAYS = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")

Range = tuple[date, date]


class AssistantError(Exception):
    """Vietnamese message for the model, shown to staff when it ends the turn."""


@dataclass(frozen=True)
class TripRow:
    id: int
    route_id: int
    route: str
    start_id: int
    end_id: int
    start: time
    bus: str
    seats: int
    price: int
    way: str = ""  # key of WAYS, empty for trips outside the centre


@dataclass
class Catalog:
    trips: list[TripRow]
    cities: dict[int, str]
    route_sizes: dict[int, int]

    def by_id(self) -> dict[int, TripRow]:
        return {t.id: t for t in self.trips}


@dataclass
class Selection:
    trips: list[TripRow]
    everything: bool  # every running trip, no filter at all
    whole_routes: bool  # no filter by time, bus type or single trip


@dataclass
class Plan:
    """A change worked out in full but not written yet."""

    kind: str
    summary: str
    payload: dict[str, Any]
    card: dict[str, Any]
    big: bool  # asks for a click in "smart" mode


def fold(text: str) -> str:
    """'Đà Nẵng' -> 'da nang'"""
    text = text.replace("đ", "d").replace("Đ", "D")
    plain = unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", plain.lower()))


def _squeeze(text: str) -> str:
    return fold(text).replace(" ", "")


def way_of(start: str, end: str) -> str:
    a, b = CENTRAL.get(_squeeze(start), 0), CENTRAL.get(_squeeze(end), 0)
    if a == b:
        return ""
    return "vao_trung" if b > a else "ra_bac"


async def load_catalog(db: AsyncSession) -> Catalog:
    cities = {
        i: n.strip() for i, n in await db.execute(select(Province.id, Province.name))
    }
    rows = await db.execute(
        select(Trip, Route, Bus.name, Bus.seat_count)
        .join(Route, Trip.route_id == Route.id)
        .join(Bus, Trip.bus_id == Bus.id)
        .where(Trip.is_active.is_(True))
        .order_by(Route.priority.desc(), Route.id, Trip.start_time, Trip.id)
    )
    trips = [
        TripRow(
            id=t.id,
            route_id=r.id,
            route=r.name.strip(),
            start_id=r.province_start_id,
            end_id=r.province_end_id,
            start=t.start_time,
            bus=bus.strip(),
            seats=int(seats),
            price=int(t.price or 0),
            way=way_of(cities.get(r.province_start_id, ""), cities.get(r.province_end_id, "")),
        )
        for t, r, bus, seats in rows
    ]
    sizes: dict[int, int] = defaultdict(int)
    for t in trips:
        sizes[t.route_id] += 1
    return Catalog(trips, cities, dict(sizes))


def as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:  # some models send a list as text
            value = json.loads(value)
        except ValueError:
            pass  # cut off: fails later instead of acting on a part of it
    items = value if isinstance(value, list) else [value]
    return [str(v).strip() for v in items if str(v).strip()]


# ---------------------------------------------------------------- trips


def _city(catalog: Catalog, text: str) -> int | None:
    """Province id, or None for any city."""
    if text.strip() in ("*", ""):
        return None
    wanted = _squeeze(text)
    for city_id, name in catalog.cities.items():
        if _squeeze(name) == wanted:
            return city_id
    raise AssistantError(
        f"Không có điểm “{text.strip()}”. Các điểm: {', '.join(catalog.cities.values())}."
    )


def _route_matches(catalog: Catalog, spec: str) -> set[int]:
    if spec.startswith("["):  # a list that was cut off, see as_list
        raise AssistantError("Danh sách tuyến bị cắt giữa chừng. Gọi lại với danh sách đầy đủ.")
    if spec == "*":
        return {t.id for t in catalog.trips}
    if m := re.fullmatch(r"#\s*(\d+)", spec):
        found = {t.id for t in catalog.trips if t.id == int(m[1])}
        if not found:
            raise AssistantError(f"Không có chuyến #{m[1]} đang chạy.")
        return found
    parts = re.split(r"\s*(?:<->|->|→|–|—|-|>)\s*", spec)
    if len(parts) != 2:
        raise AssistantError(f"Tuyến “{spec}” phải viết dạng “Điểm đi - Điểm đến”.")
    start, end = _city(catalog, parts[0]), _city(catalog, parts[1])
    found = {
        t.id
        for t in catalog.trips
        if start in (None, t.start_id) and end in (None, t.end_id)
    }
    if not found:
        raise AssistantError(f"Không có chuyến nào đang chạy trên tuyến {spec}.")
    return found


def _clock(text: str) -> time:
    m = re.fullmatch(r"(\d{1,2})\s*(?:[:hg.]\s*(\d{1,2})?)?", text.strip().lower())
    if not m or int(m[1]) > 24 or int(m[2] or 0) > 59:
        raise AssistantError(f"Giờ “{text}” không hợp lệ, viết dạng 22:00.")
    return time(int(m[1]) % 24, int(m[2] or 0))


def _time_test(spec: str):
    parts = re.split(r"\s*(?:-|–|\.\.)\s*", spec)
    if len(parts) == 1:
        exact = _clock(parts[0])
        return lambda t: (t.hour, t.minute) == (exact.hour, exact.minute)
    first, last = _clock(parts[0]), _clock(parts[1])
    if parts[1].strip().startswith("24"):
        last = time(23, 59)
    if first <= last:
        return lambda t: first <= t.replace(second=0) <= last
    return lambda t: t >= first or t.replace(second=0) <= last  # over midnight


def select_trips(catalog: Catalog, args: dict[str, Any]) -> Selection:
    routes = as_list(args.get("routes"))
    if not routes:
        raise AssistantError('Thiếu tuyến. Muốn tất cả chuyến thì routes = ["*"].')
    wanted: set[int] = set()
    for spec in routes:
        wanted |= _route_matches(catalog, spec)
    excluded: set[int] = set()
    except_routes = as_list(args.get("except_routes"))
    for spec in except_routes:
        excluded |= _route_matches(catalog, spec)
    singles = routes + except_routes
    trips = [t for t in catalog.trips if t.id in wanted - excluded]

    way = str(args.get("direction") or "").strip()
    if way:
        if way not in WAYS:
            raise AssistantError("direction phải là vao_trung hoặc ra_bac.")
        trips = [t for t in trips if t.way == way]
        if not trips:
            raise AssistantError(f"Các tuyến này không có chuyến nào chiều {WAYS[way]}.")

    times = as_list(args.get("times"))
    if times:
        in_scope, chosen = trips, set()
        for spec in times:
            test = _time_test(spec)
            hits = {t.id for t in in_scope if test(t.start)}
            if not hits:
                have = sorted({f"{t.start:%H:%M}" for t in in_scope})
                raise AssistantError(
                    f"Không có chuyến lúc {spec}. Các giờ đang chạy: {', '.join(have[:40])}."
                )
            chosen |= hits
        trips = [t for t in trips if t.id in chosen]

    buses = as_list(args.get("bus"))
    if buses:
        in_scope, chosen = trips, set()
        for spec in buses:
            words = fold(spec).split()
            hits = {t.id for t in in_scope if all(w in fold(t.bus).split() for w in words)}
            if not hits:
                have = sorted({t.bus for t in in_scope})
                raise AssistantError(
                    f"Không có loại xe “{spec}” trong các chuyến này. Đang có: {', '.join(have)}."
                )
            chosen |= hits
        trips = [t for t in trips if t.id in chosen]

    if not trips:
        raise AssistantError("Không có chuyến nào khớp yêu cầu.")
    return Selection(
        trips=trips,
        everything=len(trips) == len(catalog.trips) and not (times or buses or excluded or way),
        whole_routes=not (times or buses or any(s.startswith("#") for s in singles)),
    )


def describe(trips: list[TripRow], catalog: Catalog) -> list[dict[str, str]]:
    """One line per route: 'cả 9 chuyến' or the exact departures."""
    groups: dict[int, list[TripRow]] = defaultdict(list)
    for t in trips:
        groups[t.route_id].append(t)
    return [
        {"label": rows[0].route, "value": _departures(rows, catalog)} for rows in groups.values()
    ]


def _departures(rows: list[TripRow], catalog: Catalog) -> str:
    if len(rows) == catalog.route_sizes.get(rows[0].route_id):
        return f"cả {len(rows)} chuyến" if len(rows) > 1 else f"{rows[0].start:%H:%M} (1 chuyến)"
    if len(rows) <= 6:
        return ", ".join(f"{t.start:%H:%M} {t.bus}" for t in rows)
    return f"{len(rows)} chuyến: " + ", ".join(f"{t.start:%H:%M}" for t in rows)


def ways_text(trips: list[TripRow]) -> str:
    """'chỉ chiều vào miền Trung', or how many trips go each way."""
    counts = {w: sum(t.way == w for t in trips) for w in WAYS}
    ways = [w for w, n in counts.items() if n]
    if not ways:
        return ""
    if len(ways) == 1 and counts[ways[0]] == len(trips):
        return f"chỉ chiều {WAYS[ways[0]]}"
    return ", ".join(f"{counts[w]} chuyến {WAYS[w]}" for w in ways)


_CENTRAL_WORDS = r"(?:trung|hue|da nang|hoi an|phong nha)"
_SAID_WAYS = {
    "vao_trung": re.compile(
        rf"\bvao (?:(?:mien|trong|cac|tp|thanh pho) )*{_CENTRAL_WORDS}\b"
        r"|\b(?:den|xuong|di) mien trung\b|\bchieu vao\b"
    ),
    "ra_bac": re.compile(
        r"\b(?:ra|ve|len) (?:(?:mien|ngoai|lai) )*(?:bac|ha noi|hn|sa ?pa|ninh binh)\b|\bchieu ra\b"
    ),
}


def mentioned_ways(text: str) -> set[str]:
    """Directions written out in a message, read by code like `mentioned_days`."""
    plain = fold(text)
    return {way for way, words in _SAID_WAYS.items() if words.search(plain)}


def in_words(trips: list[TripRow], catalog: Catalog, everything: bool = False) -> str:
    if everything:
        return f"tất cả {len(trips)} chuyến"
    rows = describe(trips, catalog)
    text = "; ".join(f"{r['label']} ({r['value']})" for r in rows[:3])
    if len(rows) <= 3:
        return text
    ways = ways_text(trips)
    return f"{text}; và {len(rows) - 3} tuyến khác" + (f" ({ways})" if ways else "")


# ---------------------------------------------------------------- dates


def parse_dates(value: Any, today: date) -> list[Range]:
    """Sorted ranges without overlaps; days that are already over are dropped."""
    ranges: list[Range] = []
    for spec in as_list(value):
        parts = re.split(r"\s*(?:\.\.|/|\bto\b)\s*", spec)
        try:
            start = date.fromisoformat(parts[0])
            end = date.fromisoformat(parts[1]) if len(parts) == 2 else start
        except ValueError:
            raise AssistantError(
                f"Ngày “{spec}” phải viết dạng YYYY-MM-DD hoặc YYYY-MM-DD..YYYY-MM-DD."
            ) from None
        if end < start:
            raise AssistantError(f"Khoảng ngày “{spec}” bị ngược.")
        if end < today:
            raise AssistantError(f"Ngày {spec} đã qua, hôm nay là {today.isoformat()}.")
        if end > today + timedelta(days=MAX_DAYS_AHEAD):
            raise AssistantError(f"Ngày {spec} quá xa, hôm nay là {today.isoformat()}.")
        ranges.append((max(start, today), end))
    if not ranges:
        raise AssistantError("Thiếu ngày áp dụng.")
    ranges.sort()
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        last = merged[-1]
        if start <= last[1] + timedelta(days=1):
            merged[-1] = (last[0], max(last[1], end))
        else:
            merged.append((start, end))
    return merged


_DAY_WORDS = (
    (re.compile(r"\b(?:hôm|sáng|trưa|chiều|tối|đêm)\s+nay\b"), 0),
    (re.compile(r"\bmai\b(?!\s+châu)"), 1),
    (re.compile(r"\b(?:ngày\s+kia|ngày\s+mốt)\b"), 2),
)
_DAY_MONTH = re.compile(r"(?<![\d/.-])(\d{1,2})\s*[/-]\s*(\d{1,2})(?:\s*[/-]\s*(20\d\d))?(?![\d/])")


def mentioned_days(text: str, today: date) -> set[date]:
    """Days written out in a message: 'ngày mai', '30/12', '2/1/2027'.

    Read by code, not by the model, to catch a model that picks another day.
    """
    text = unicodedata.normalize("NFC", text).lower()
    out = {today + timedelta(days=n) for word, n in _DAY_WORDS if word.search(text)}
    for day, month, year in _DAY_MONTH.findall(text):
        try:
            found = date(int(year or today.year), int(month), int(day))
            if not year and found < today:
                found = found.replace(year=today.year + 1)
        except ValueError:  # 24/7, 29/2...
            continue
        out.add(found)
    return out


def day_text(day: date) -> str:
    return f"{_WEEKDAYS[day.weekday()]} {day:%d/%m/%Y}"


def dates_text(ranges: list[Range]) -> str:
    parts = [
        day_text(a) if a == b else f"{a:%d/%m} đến {b:%d/%m/%Y} ({(b - a).days + 1} ngày)"
        for a, b in ranges
    ]
    return ", ".join(parts[:6]) + (f" và {len(parts) - 6} đợt khác" if len(parts) > 6 else "")


def day_count(ranges: list[Range]) -> int:
    return sum((b - a).days + 1 for a, b in ranges)


def subtract(piece: Range, cuts: list[Range]) -> list[Range]:
    """What is left of `piece` after removing the sorted, disjoint `cuts`."""
    start, end = piece
    out: list[Range] = []
    for a, b in cuts:
        if b < start or a > end:
            continue
        if a > start:
            out.append((start, a - timedelta(days=1)))
        start = b + timedelta(days=1)
    if start <= end:
        out.append((start, end))
    return out


def money(amount: int) -> str:
    return f"{amount:,}đ".replace(",", ".")
