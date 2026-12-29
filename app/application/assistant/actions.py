"""Changes the assistant can make: plan, apply, undo.

`plan_*` resolves a request into exact ids, dates and prices without writing.
`apply` writes that plan and returns what `undo` needs. A plan is stored
between the two, so staff confirm precisely what will be written.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.assistant.scope import (
    BLOCK_NAMES,
    AssistantError,
    Catalog,
    Plan,
    Range,
    Selection,
    TripRow,
    dates_text,
    day_count,
    describe,
    fold,
    in_words,
    money,
    subtract,
    ways_text,
)
from app.application.assistant.tickets import apply_ticket, undo_ticket
from app.application.booking.booking_tickets import sold_seats
from app.infrastructure.persistence.models import (
    AssistantAction,
    HolidaySurcharge,
    HolidaySurchargeRoute,
    HolidaySurchargeTrip,
    Trip,
    TripBlock,
)

# Above either, a closure waits for a click in "smart" mode.
BIG_TRIPS = 30
BIG_DAYS = 7
CARD_ROWS = 20  # staff must see every route they are about to close
MAX_BLOCK_ROWS = 4000
MIN_PRICE, MAX_PRICE = 10_000, 20_000_000
MIN_AMOUNT, MAX_AMOUNT = 1_000, 5_000_000



@dataclass
class PriceRule:
    """Exactly one of the three; amount is a change, price the final price."""

    amount: int | None = None
    percent: float | None = None
    price: int | None = None

    def new_price(self, old: int) -> int:
        if self.price is not None:
            return self.price
        if self.amount is not None:
            return old + self.amount
        return round(old * (1 + (self.percent or 0) / 100) / 10_000) * 10_000


@dataclass
class _Lines:
    rows: list[dict[str, str]] = field(default_factory=list)

    def card(self, title: str, when: str, scope: str, warnings: list[str]) -> dict[str, Any]:
        return {
            "title": title,
            "when": when,
            "scope": scope,
            "rows": self.rows[:CARD_ROWS],
            "more": max(0, len(self.rows) - CARD_ROWS),
            "warnings": warnings,
        }


def _iso(ranges: list[Range]) -> list[list[str]]:
    return [[a.isoformat(), b.isoformat()] for a, b in ranges]


def _ranges(value: list[list[str]]) -> list[Range]:
    return [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in value]


def _overlap(start_col, end_col, ranges: list[Range]):
    return or_(*(and_(start_col <= b, end_col >= a) for a, b in ranges))


def count_text(sel: Selection) -> str:
    routes = len({t.route_id for t in sel.trips})
    if sel.everything:
        return f"Tất cả {len(sel.trips)} chuyến"
    ways = ways_text(sel.trips)
    return f"{len(sel.trips)} chuyến, {routes} tuyến" + (f" ({ways})" if ways else "")


async def _booked(db: AsyncSession, trip_ids: list[int], ranges: list[Range]) -> int:
    sold = sold_seats()
    return int(
        await db.scalar(
            select(func.coalesce(func.sum(sold.c.quantity), 0)).where(
                sold.c.trip_id.in_(trip_ids),
                or_(*(sold.c.booking_date.between(a, b) for a, b in ranges)),
            )
        )
        or 0
    )


# ---------------------------------------------------------------- closures


async def _blocks(
    db: AsyncSession, trip_ids: list[int] | None, ranges: list[Range], *, lock: bool = False
) -> list[TripBlock]:
    """Blocks of these trips plus those that close every trip; None = all blocks."""
    stmt = select(TripBlock).where(_overlap(TripBlock.start_date, TripBlock.end_date, ranges))
    if trip_ids is not None:
        stmt = stmt.where(or_(TripBlock.trip_id.is_(None), TripBlock.trip_id.in_(trip_ids)))
    stmt = stmt.order_by(TripBlock.start_date, TripBlock.id)
    return list((await db.scalars(stmt.with_for_update() if lock else stmt)).all())


def _missing(
    owner: int | None, ranges: list[Range], block_type: str, blocks: list[TripBlock]
) -> list[Range]:
    """Days in `ranges` on which `owner` is not closed this way yet."""
    left = ranges
    for b in blocks:
        if b.block_type == block_type and b.trip_id in (None, owner):
            left = [p for r in left for p in subtract(r, [(b.start_date, b.end_date)])]
    return left


async def closures_text(
    db: AsyncSession, trip_ids: list[int] | None, ranges: list[Range]
) -> str:
    """Which closures cover these trips and where each came from; empty = none.

    The same day can be closed by several people, so "why is it still closed"
    needs more than yes or no.
    """
    blocks = await _blocks(db, trip_ids, ranges)
    if not blocks:
        return ""
    ours: set[int] = set()
    for undo_data in await db.scalars(
        select(AssistantAction.undo).where(
            AssistantAction.kind.in_(("close", "open")), AssistantAction.status == "applied"
        )
    ):
        ours |= {c["id"] for c in (undo_data or {}).get("created", [])}
    groups: dict[tuple, list[TripBlock]] = defaultdict(list)
    for b in blocks:
        key = (b.start_date, b.end_date, b.block_type, b.note or "", b.id in ours)
        groups[key].append(b)
    parts = []
    for (start, end, kind, note, by_chat), rows in list(groups.items())[:6]:
        everyone = any(b.trip_id is None for b in rows)
        who = "tất cả chuyến" if everyone else f"{len({b.trip_id for b in rows})} chuyến"
        parts.append(
            f"{who} khoá {BLOCK_NAMES.get(kind, kind)} {dates_text([(start, end)])}"
            + (f", ghi chú “{note[:60]}”" if note else "")
            + (", khoá qua trợ lý" if by_chat else ", khoá ở trang quản trị, không qua trợ lý")
        )
    return "; ".join(parts)


async def _other_way(
    db: AsyncSession, catalog: Catalog, sel: Selection, ranges: list[Range]
) -> list[str]:
    """Warn when the way back, which staff did not ask to close, is closed as well."""
    pairs = {(t.end_id, t.start_id) for t in sel.trips if t.way}
    chosen = {t.id for t in sel.trips}
    back = [t.id for t in catalog.trips if (t.start_id, t.end_id) in pairs and t.id not in chosen]
    if not back or not (found := await closures_text(db, back, ranges)):
        return []
    return [f"Chiều ngược lại đang bị khoá sẵn từ trước: {found}. Còn chỗ thì nhắn tôi mở lại."]


async def plan_close(
    db: AsyncSession, catalog: Catalog, sel: Selection, ranges: list[Range], block_type: str,
    note: str | None,
) -> Plan:
    if block_type not in BLOCK_NAMES:
        raise AssistantError("Loại khoá phải là sold_out hoặc off_day.")
    ids = [t.id for t in sel.trips]
    if not sel.everything and len(ids) * len(ranges) > MAX_BLOCK_ROWS:
        raise AssistantError("Quá nhiều đợt ngày rời nhau. Hãy chia nhỏ yêu cầu.")
    blocks = await _blocks(db, ids, ranges)
    owners: list[int | None] = [None] if sel.everything else list(ids)
    if not any(_missing(o, ranges, block_type, blocks) for o in owners):
        raise AssistantError("Các chuyến này đã khoá sẵn đúng ngày đó, không cần làm gì.")
    booked = await _booked(db, ids, ranges)
    name = BLOCK_NAMES[block_type]
    warnings = []
    if booked:
        warnings.append(
            f"Đã có {booked} vé đặt trong các chuyến này. Vé đã đặt vẫn giữ nguyên"
            + (", cần liên hệ khách." if block_type == "off_day" else ".")
        )
    warnings += await _other_way(db, catalog, sel, ranges)
    when = dates_text(ranges)
    return Plan(
        kind="close",
        summary=f"Khoá {name} {in_words(sel.trips, catalog, sel.everything)}, {when}",
        payload={
            "trip_ids": None if sel.everything else ids,
            "ranges": _iso(ranges),
            "block_type": block_type,
            "note": note or None,
        },
        card=_Lines([] if sel.everything else describe(sel.trips, catalog)).card(
            f"Khoá {name}", when, count_text(sel), warnings
        ),
        big=sel.everything
        or len(ids) > BIG_TRIPS
        or day_count(ranges) > BIG_DAYS
        or (block_type == "off_day" and booked > 0),
    )


async def plan_open(
    db: AsyncSession, catalog: Catalog, sel: Selection, ranges: list[Range]
) -> Plan:
    ids = [t.id for t in sel.trips]
    blocks = await _blocks(db, ids, ranges)
    if not blocks:
        raise AssistantError("Các chuyến này không bị khoá trong những ngày đó.")
    closed_all = any(b.trip_id is None for b in blocks)
    owners = {b.trip_id for b in blocks}
    trips = sel.trips if closed_all else [t for t in sel.trips if t.id in owners]
    warnings = []
    if closed_all and not sel.everything:
        warnings.append(
            "Ngày này đang khoá tất cả chuyến. Các chuyến khác vẫn khoá, chỉ mở các chuyến ở đây."
        )
    when = dates_text(ranges)
    everything = sel.everything and closed_all
    return Plan(
        kind="open",
        summary=f"Mở bán lại {in_words(trips, catalog, everything)}, {when}",
        payload={"trip_ids": None if sel.everything else ids, "ranges": _iso(ranges)},
        card=_Lines([] if everything else describe(trips, catalog)).card(
            "Mở bán lại", when, count_text(Selection(trips, everything, sel.whole_routes)), warnings
        ),
        big=everything or len(trips) > BIG_TRIPS or day_count(ranges) > BIG_DAYS,
    )


def _snapshot(b: TripBlock) -> dict[str, Any]:
    return {
        "trip_id": b.trip_id,
        "start": b.start_date.isoformat(),
        "end": b.end_date.isoformat(),
        "type": b.block_type,
        "note": b.note,
    }


def _block(trip_id: int | None, days: Range, block_type: str, note: str | None) -> TripBlock:
    return TripBlock(
        trip_id=trip_id, start_date=days[0], end_date=days[1], block_type=block_type, note=note
    )


async def _write_blocks(
    db: AsyncSession, removed: list[TripBlock], created: list[TripBlock]
) -> dict[str, Any]:
    undo = {"removed": [_snapshot(b) for b in removed]}
    for b in removed:
        await db.delete(b)
    db.add_all(created)
    await db.flush()
    return {**undo, "created": [{"id": b.id, **_snapshot(b)} for b in created]}


async def _apply_close(db: AsyncSession, p: dict[str, Any]) -> dict[str, Any]:
    ids, ranges, kind = p["trip_ids"], _ranges(p["ranges"]), p["block_type"]
    if ids is not None:  # a trip deleted since the plan was made
        ids = list(await db.scalars(select(Trip.id).where(Trip.id.in_(ids))))
    blocks = await _blocks(db, ids, ranges, lock=True)
    by_owner: dict[int | None, list[TripBlock]] = defaultdict(list)
    for b in blocks:
        by_owner[b.trip_id].append(b)
    removed: list[TripBlock] = []
    created: list[TripBlock] = []
    for owner in [None] if ids is None else ids:
        # The other kind of block on the same days would hide the new one.
        for b in by_owner[owner]:
            if b.block_type != kind:
                removed.append(b)
                created += [
                    _block(owner, piece, b.block_type, b.note)
                    for piece in subtract((b.start_date, b.end_date), ranges)
                ]
        same = by_owner[owner] if owner is None else by_owner[owner] + by_owner[None]
        created += [
            _block(owner, piece, kind, p.get("note"))
            for piece in _missing(owner, ranges, kind, same)
        ]
    return await _write_blocks(db, removed, created)


async def _apply_open(db: AsyncSession, p: dict[str, Any]) -> dict[str, Any]:
    ids, ranges = p["trip_ids"], _ranges(p["ranges"])
    blocks = await _blocks(db, ids, ranges, lock=True)
    created: list[TripBlock] = []
    others: list[int] = []
    if ids is not None and any(b.trip_id is None for b in blocks):
        others = list(await db.scalars(select(Trip.id).where(Trip.id.not_in(ids))))
    for b in blocks:
        whole = (b.start_date, b.end_date)
        created += [
            _block(b.trip_id, piece, b.block_type, b.note) for piece in subtract(whole, ranges)
        ]
        if b.trip_id is None:
            # Only some trips reopen: the rest keep a block of their own.
            for a, z in ranges:
                days = (max(a, b.start_date), min(z, b.end_date))
                if days[0] <= days[1]:
                    created += [_block(i, days, b.block_type, b.note) for i in others]
    return await _write_blocks(db, blocks, created)


async def _undo_blocks(db: AsyncSession, undo: dict[str, Any]) -> None:
    created = {c["id"]: c for c in undo["created"]}
    rows = list(
        await db.scalars(
            select(TripBlock).where(TripBlock.id.in_(list(created) or [0])).with_for_update()
        )
    )
    if len(rows) != len(created) or any(
        {"id": b.id, **_snapshot(b)} != created[b.id] for b in rows
    ):
        raise AssistantError(
            "Lịch khoá đã bị sửa sau thao tác này nên không hoàn tác tự động được."
        )
    for b in rows:
        await db.delete(b)
    trip_ids = {r["trip_id"] for r in undo["removed"]} - {None}
    alive = set(await db.scalars(select(Trip.id).where(Trip.id.in_(trip_ids or {0}))))
    for r in undo["removed"]:
        if r["trip_id"] is None or r["trip_id"] in alive:
            days = (date.fromisoformat(r["start"]), date.fromisoformat(r["end"]))
            db.add(_block(r["trip_id"], days, r["type"], r["note"]))


# ---------------------------------------------------------------- prices


def _price_lines(
    trips: list[TripRow], new: dict[int, int], catalog: Catalog
) -> list[dict[str, str]]:
    """Trips of a route with the same old and new price share a line."""
    groups: dict[tuple[int, int, int], list[TripRow]] = defaultdict(list)
    for t in trips:
        groups[(t.route_id, t.price, new[t.id])].append(t)
    out = []
    for (_, old, price), rows in groups.items():
        line = describe(rows, catalog)[0]
        change = f"{money(old)} → {money(price)}"
        out.append({"label": f"{line['label']}: {line['value']}", "value": change})
    return out


def _titled(name: str) -> str:
    """'Tết 2027' -> 'Phụ thu Tết 2027'; the model often writes the word itself."""
    return name if fold(name).startswith("phu thu") else f"Phụ thu {name}"


def _rule_text(rule: PriceRule) -> str:
    if rule.price is not None:
        return f"thành {money(rule.price)}"
    if rule.amount is not None:
        return ("+" if rule.amount > 0 else "-") + money(abs(rule.amount))
    return f"{rule.percent:+g}%"


async def plan_base_price(
    db: AsyncSession, catalog: Catalog, sel: Selection, rule: PriceRule
) -> Plan:
    new = {t.id: rule.new_price(t.price) for t in sel.trips}
    trips = [t for t in sel.trips if new[t.id] != t.price]
    if not trips:
        raise AssistantError("Giá các chuyến này đã đúng mức đó, không cần đổi.")
    wrong = next((t for t in trips if not MIN_PRICE <= new[t.id] <= MAX_PRICE), None)
    if wrong:
        raise AssistantError(
            f"Giá mới của {wrong.route} {wrong.start:%H:%M} sẽ là {money(new[wrong.id])}, "
            "không hợp lý. Kiểm tra lại số tiền (đơn vị đồng)."
        )
    changed = Selection(trips, sel.everything and len(trips) == len(sel.trips), sel.whole_routes)
    return Plan(
        kind="base_price",
        summary=f"Đổi giá gốc {in_words(trips, catalog, changed.everything)}, {_rule_text(rule)}",
        payload={"prices": {str(t.id): [t.price, new[t.id]] for t in trips}},
        card=_Lines(_price_lines(trips, new, catalog)).card(
            "Đổi giá gốc", "Mọi ngày, từ bây giờ", count_text(changed), []
        ),
        big=True,
    )


async def _set_prices(db: AsyncSession, prices: dict[str, list[int]], old: int, new: int) -> None:
    ids = [int(i) for i in prices]
    rows = list(await db.scalars(select(Trip).where(Trip.id.in_(ids)).with_for_update()))
    if len(rows) != len(ids) or any(int(t.price) != prices[str(t.id)][old] for t in rows):
        raise AssistantError("Giá của một số chuyến vừa bị sửa ở nơi khác. Hãy nhắn lại yêu cầu.")
    for t in rows:
        t.price = prices[str(t.id)][new]


# ---------------------------------------------------------------- surcharges


async def live_surcharges(
    db: AsyncSession, today: date, ranges: list[Range] | None = None
) -> list[HolidaySurcharge]:
    stmt = select(HolidaySurcharge).where(
        HolidaySurcharge.is_active.is_(True), HolidaySurcharge.end_date >= today
    )
    if ranges:
        stmt = stmt.where(_overlap(HolidaySurcharge.start_date, HolidaySurcharge.end_date, ranges))
    stmt = stmt.order_by(HolidaySurcharge.start_date, HolidaySurcharge.id)
    return list((await db.scalars(stmt)).all())


async def surcharge_lines(
    db: AsyncSession, rule: HolidaySurcharge, catalog: Catalog
) -> list[dict[str, str]]:
    out = []
    if rule.global_surcharge_amount:
        out.append({"label": "Tất cả chuyến", "value": f"+{money(rule.global_surcharge_amount)}"})
    routes = {t.route_id: t.route for t in catalog.trips}
    route_rows = await db.scalars(
        select(HolidaySurchargeRoute).where(HolidaySurchargeRoute.holiday_surcharge_id == rule.id)
    )
    for r in route_rows:
        if r.route_surcharge_amount and r.route_id in routes:
            amount = f"+{money(r.route_surcharge_amount)}"
            out.append({"label": routes[r.route_id], "value": amount})
    trips = catalog.by_id()
    amounts: dict[tuple[int, int], list[TripRow]] = defaultdict(list)
    trip_rows = await db.scalars(
        select(HolidaySurchargeTrip).where(HolidaySurchargeTrip.holiday_surcharge_id == rule.id)
    )
    for r in trip_rows:
        if t := trips.get(r.trip_id):
            amounts[(t.route_id, int(r.trip_surcharge_amount))].append(t)
    for (_, amount), rows in amounts.items():
        line = describe(sorted(rows, key=lambda t: t.start), catalog)[0]
        out.append({"label": f"{line['label']}: {line['value']}", "value": f"+{money(amount)}"})
    return out


async def find_surcharges(db: AsyncSession, text: str, today: date) -> list[HolidaySurcharge]:
    rules = await live_surcharges(db, today)
    if m := text.strip().lstrip("#"):
        found = [r for r in rules if str(r.id) == m]
        words = set(fold(text).split())
        found = found or [r for r in rules if words and words <= set(fold(r.name).split())]
        if found:
            return found
    have = "; ".join(
        f"#{r.id} {r.name} ({dates_text([(r.start_date, r.end_date)])})" for r in rules
    )
    if not have:
        raise AssistantError("Hiện không có phụ thu nào.")
    raise AssistantError(f"Không tìm thấy phụ thu “{text}”. Đang có: {have}.")


async def plan_surcharge(
    db: AsyncSession, catalog: Catalog, sel: Selection, ranges: list[Range], rule: PriceRule,
    name: str, replaces: str | None, today: date,
) -> Plan:
    new = {t.id: rule.new_price(t.price) for t in sel.trips}
    amounts = {t.id: new[t.id] - t.price for t in sel.trips}
    if min(amounts.values()) <= 0:
        t = min(sel.trips, key=lambda t: amounts[t.id])
        raise AssistantError(
            f"Giá theo ngày chỉ tăng được, không giảm. {t.route} {t.start:%H:%M} đang là "
            f"{money(t.price)}, mức mới là {money(new[t.id])}."
        )
    if not MIN_AMOUNT <= max(amounts.values()) <= MAX_AMOUNT:
        raise AssistantError(
            f"Mức tăng {money(max(amounts.values()))} không hợp lý. Số tiền tính bằng đồng, "
            "ví dụ 50k = 50000."
        )
    old = await find_surcharges(db, replaces, today) if replaces else []
    old_ids = {r.id for r in old}

    flat = rule.amount is not None
    payload: dict[str, Any] = {
        "name": name[:200],
        "ranges": _iso(ranges),
        "replace_ids": sorted(old_ids),
        "everyone": 0,
        "routes": {},
        "trips": {},
    }
    if flat and sel.everything:
        payload["everyone"] = rule.amount
    elif flat and sel.whole_routes:
        payload["routes"] = {str(t.route_id): rule.amount for t in sel.trips}
    else:
        payload["trips"] = {str(i): a for i, a in amounts.items()}

    warnings = [f"Thay cho “{r.name}” đang áp dụng." for r in old]
    for other in await live_surcharges(db, today, ranges):
        if other.id not in old_ids:
            warnings.append(
                f"Trùng ngày với “{other.name}”, hai khoản sẽ cộng dồn ở chuyến áp dụng cả hai."
            )
    booked = await _booked(db, [t.id for t in sel.trips], ranges)
    if booked:
        warnings.append(f"{booked} vé đã đặt trong những ngày này giữ giá cũ.")

    if flat and sel.everything:
        rows = [{"label": "Mỗi vé", "value": f"+{money(rule.amount or 0)}"}]
    elif flat:
        rows = [
            {"label": f"{r['label']}: {r['value']}", "value": f"+{money(rule.amount or 0)}"}
            for r in describe(sel.trips, catalog)
        ]
    else:
        rows = _price_lines(sel.trips, new, catalog)
    when = dates_text(ranges)
    return Plan(
        kind="surcharge_add",
        summary=f"{_titled(name)}: {_rule_text(rule)} "
        f"{in_words(sel.trips, catalog, sel.everything)}, {when}",
        payload=payload,
        card=_Lines(rows).card(_titled(name), when, count_text(sel), warnings),
        big=True,
    )


async def plan_remove_surcharge(
    db: AsyncSession, catalog: Catalog, text: str, today: date
) -> Plan:
    rules = await find_surcharges(db, text, today)
    if len({r.name for r in rules}) > 1:
        have = "; ".join(f"#{r.id} {r.name}" for r in rules)
        raise AssistantError(f"Có nhiều phụ thu khớp, cần chọn một: {have}.")
    rows = [line for r in rules for line in await surcharge_lines(db, r, catalog)]
    when = dates_text([(r.start_date, r.end_date) for r in rules])
    return Plan(
        kind="surcharge_remove",
        summary=f"Bỏ “{rules[0].name}”, {when}",
        payload={"ids": [r.id for r in rules]},
        card=_Lines(rows).card(f"Bỏ “{rules[0].name}”", when, "", []),
        big=True,
    )


async def _switch_surcharges(db: AsyncSession, ids: list[int], active: bool) -> None:
    rows = list(
        await db.scalars(
            select(HolidaySurcharge).where(HolidaySurcharge.id.in_(ids or [0])).with_for_update()
        )
    )
    if len(rows) != len(ids) or any(bool(r.is_active) is active for r in rows):
        raise AssistantError("Phụ thu này vừa bị sửa ở nơi khác. Hãy nhắn lại yêu cầu.")
    for r in rows:
        r.is_active = active


async def _apply_surcharge(db: AsyncSession, p: dict[str, Any]) -> dict[str, Any]:
    await _switch_surcharges(db, p["replace_ids"], False)
    trip_ids = [int(i) for i in p["trips"]]
    alive = set(await db.scalars(select(Trip.id).where(Trip.id.in_(trip_ids or [0]))))
    ranges = _ranges(p["ranges"])
    created = []
    for i, (start, end) in enumerate(ranges, 1):
        row = HolidaySurcharge(
            name=p["name"] + (f" ({i}/{len(ranges)})" if len(ranges) > 1 else ""),
            start_date=start,
            end_date=end,
            global_surcharge_amount=p["everyone"],
            is_active=True,
            priority=0,
        )
        db.add(row)
        await db.flush()
        db.add_all(
            HolidaySurchargeRoute(
                holiday_surcharge_id=row.id, route_id=int(r), route_surcharge_amount=a
            )
            for r, a in p["routes"].items()
        )
        db.add_all(
            HolidaySurchargeTrip(
                holiday_surcharge_id=row.id, trip_id=int(t), trip_surcharge_amount=a
            )
            for t, a in p["trips"].items()
            if int(t) in alive
        )
        created.append(row.id)
    return {"created": created, "replaced": p["replace_ids"]}


# ---------------------------------------------------------------- entry points


def done_summary(summary: str, undo: dict[str, Any]) -> str:
    """A ticket gets its code only when it is written."""
    return f"{summary}, mã {undo['code']}" if "code" in undo else summary


async def apply(db: AsyncSession, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Write a plan; the caller commits. Returns the data for `undo`."""
    if kind == "close":
        return await _apply_close(db, payload)
    if kind == "open":
        return await _apply_open(db, payload)
    if kind == "base_price":
        await _set_prices(db, payload["prices"], 0, 1)
        return {}
    if kind == "surcharge_add":
        return await _apply_surcharge(db, payload)
    if kind == "surcharge_remove":
        await _switch_surcharges(db, payload["ids"], False)
        return {}
    if kind == "ticket":
        return await apply_ticket(db, payload)
    raise AssistantError("Thao tác không hỗ trợ.")


async def undo(db: AsyncSession, kind: str, payload: dict[str, Any], data: dict[str, Any]) -> None:
    if kind in ("close", "open"):
        await _undo_blocks(db, data)
    elif kind == "base_price":
        await _set_prices(db, payload["prices"], 1, 0)
    elif kind == "surcharge_add":
        # Switched off, not deleted: it stays visible on the surcharge page.
        await _switch_surcharges(db, data["created"], False)
        await _switch_surcharges(db, data["replaced"], True)
    elif kind == "surcharge_remove":
        await _switch_surcharges(db, payload["ids"], True)
    elif kind == "ticket":
        await undo_ticket(db, data)
    else:
        raise AssistantError("Thao tác không hỗ trợ.")
