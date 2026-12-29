"""Tools offered to the model. Writes go through a plan; reads return short text.

There is no "confirm" tool on purpose: only a person can confirm.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.assistant import actions
from app.application.assistant.scope import (
    AssistantError,
    Catalog,
    Plan,
    WAYS,
    Range,
    TripRow,
    as_list,
    dates_text,
    day_text,
    describe,
    load_catalog,
    mentioned_days,
    mentioned_ways,
    money,
    parse_dates,
    select_trips,
)
from app.application.assistant.tickets import PAID_VIA, plan_ticket
from app.application.assistant.trace import Step, Trace
from app.application.booking import payment_expiry
from app.application.booking.booking_tickets import sold_seats
from app.application.booking.pricing import calculate_breakdown
from app.application.booking.trip_blocks import block_map
from app.core.config import Settings
from app.infrastructure.persistence.models import AssistantAction, TripBlock

STATUS_TRIPS = 40
TABLE_ROWS = 60

_LIST = {"type": "array", "items": {"type": "string"}}
_SCOPE = {
    "routes": _LIST,
    "times": _LIST,
    "bus": _LIST,
    "except_routes": _LIST,
    "direction": {
        "type": "string",
        "enum": list(WAYS),
        "description": "only trips going this way, for trips to, from or inside miền Trung",
    },
}
_DATES = {"dates": _LIST}
_PRICE = {
    "amount": {"type": "integer", "description": "change in VND"},
    "percent": {"type": "number"},
    "price": {"type": "integer", "description": "final price in VND"},
}
_LAST = {
    "last_step": {
        "type": "boolean",
        "description": "false only if you must see this result before another call",
    }
}


def _tool(
    name: str, description: str, required: list[str], /, **props: Any
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": props, "required": required},
        },
    }


TOOLS = [
    _tool(
        "issue_ticket",
        "Create a confirmed ticket for one customer in one direction (xuất vé, tạo vé, đặt vé).",
        ["name", "phone", "route", "date", "tickets", "paid", "last_step"],
        name={"type": "string", "description": "customer's name as written, without anh, chị"},
        phone={"type": "string", "description": "WhatsApp number exactly as written"},
        route={"type": "string", "description": "A - B"},
        date={"type": "string", "description": "YYYY-MM-DD"},
        time={"type": "string"},
        tickets={
            "type": "array",
            "description": "one entry per bus type",
            "items": {
                "type": "object",
                "properties": {"bus": {"type": "string"}, "quantity": {"type": "integer"}},
                "required": ["quantity"],
            },
        },
        pickup={"type": "string", "description": "only if the staff name a pickup point"},
        hotel={"type": "string", "description": "hotel name or address, for pickup at a hotel"},
        dropoff={"type": "string", "description": "only if the staff name a drop-off point"},
        paid={"type": "string", "enum": ["unpaid", *PAID_VIA]},
        paid_amount={"type": "integer", "description": "only if the staff say how much"},
        note={"type": "string", "description": "customer's request, for the driver"},
        staff_note={"type": "string", "description": "internal: deposit, agreed price"},
        **_LAST,
    ),
    _tool(
        "close_trips",
        "Stop selling trips on some dates. sold_out = hết vé, off_day = xe nghỉ, không chạy.",
        ["routes", "dates", "type", "last_step"],
        **_SCOPE,
        **_DATES,
        type={"type": "string", "enum": ["sold_out", "off_day"]},
        **_LAST,
    ),
    _tool(
        "open_trips",
        "Sell closed trips again on some dates.",
        ["routes", "dates", "last_step"],
        **_SCOPE,
        **_DATES,
        **_LAST,
    ),
    _tool(
        "add_surcharge",
        "Raise ticket prices on some dates (phụ thu lễ, tết). Give one of amount, percent, price.",
        ["name", "routes", "dates", "last_step"],
        name={"type": "string", "description": "short Vietnamese name, e.g. Phụ thu Tết 2027"},
        **_SCOPE,
        **_DATES,
        **_PRICE,
        replaces={
            "type": "string",
            "description": "name or #id of the current surcharge this one takes the place of",
        },
        **_LAST,
    ),
    _tool(
        "remove_surcharge",
        "End a surcharge.",
        ["surcharge", "last_step"],
        surcharge={"type": "string", "description": "name or #id"},
        **_LAST,
    ),
    _tool(
        "set_base_price",
        "Change the normal price for every date. Give one of amount (may be negative), percent, "
        "price.",
        ["routes", "last_step"],
        **_SCOPE,
        **_PRICE,
        **_LAST,
    ),
    _tool(
        "trip_status",
        "Price, seats left and closed or open for trips on one date.",
        ["routes", "date"],
        **_SCOPE,
        date={"type": "string"},
    ),
    _tool("list_rules", "All closed dates and surcharges from today on.", []),
    _tool(
        "undo_last",
        "Undo the last change made in this chat. Only that change: older closures stay.",
        ["last_step"],
        **_LAST,
    ),
]
LABELS = {
    "issue_ticket": "Xuất vé",
    "close_trips": "Khoá chuyến",
    "open_trips": "Mở bán lại",
    "add_surcharge": "Thêm phụ thu",
    "remove_surcharge": "Bỏ phụ thu",
    "set_base_price": "Đổi giá gốc",
    "trip_status": "Xem tình trạng chuyến",
    "list_rules": "Xem lịch khoá và phụ thu",
    "undo_last": "Hoàn tác",
}
_ARG_NAMES = {
    "phone": "số",
    "route": "tuyến",
    "routes": "tuyến",
    "except_routes": "trừ",
    "direction": "chiều",
    "times": "giờ",
    "time": "giờ",
    "bus": "loại xe",
    "dates": "ngày",
    "date": "ngày",
    "surcharge": "phụ thu",
    "replaces": "thay cho",
    "amount": "mức",
    "percent": "phần trăm",
    "price": "giá",
    "pickup": "đón",
    "hotel": "đón tại khách sạn",
    "dropoff": "trả",
}
WRITES = {
    "issue_ticket",
    "close_trips",
    "open_trips",
    "add_surcharge",
    "remove_surcharge",
    "set_base_price",
}


def _request_text(args: dict[str, Any]) -> str:
    """'tuyến Hà Nội - Sapa, giờ 22:00, ngày 2026-12-28'"""
    parts = [
        f"{name} {' + '.join(values)}"
        for key, name in _ARG_NAMES.items()
        if (values := as_list(args.get(key))) and values != ["0"]
    ]
    text = ", ".join(parts).replace("tuyến *,", "tất cả tuyến,")
    for way, name in WAYS.items():
        text = text.replace(f"chiều {way}", f"chiều {name}")
    return text


def _price_rule(args: dict[str, Any]) -> actions.PriceRule:
    # Some models send the unused ones as 0 or null.
    given = {
        k: args[k] for k in ("amount", "percent", "price") if args.get(k) not in (None, "", 0, "0")
    }
    if len(given) != 1:
        raise AssistantError("Cần đúng một trong amount, percent, price.")
    key, value = next(iter(given.items()))
    try:
        number = float(str(value).replace(",", "").replace("%", "").strip())
    except ValueError:
        raise AssistantError(f"{key} phải là số, ví dụ 50000.") from None
    if key == "percent":
        if not -90 <= number <= 300:
            raise AssistantError("Phần trăm không hợp lý.")
        return actions.PriceRule(percent=number)
    return actions.PriceRule(**{key: int(number)})


@dataclass
class TurnState:
    actions: list[AssistantAction] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    undone: list[str] = field(default_factory=list)


class AssistantTools:
    def __init__(
        self,
        db: AsyncSession,
        settings: Settings,
        *,
        user_id: int,
        message_id: int,
        text: str,
        heard: str,
        confirm_mode: str,
        undo_last: Callable[[], Awaitable[list[str]]],
        trace: Trace,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._message_id = message_id
        self._confirm_mode = confirm_mode
        self._undo_last = undo_last
        self._trace = trace
        self._step: Step | None = None
        self._tz = payment_expiry._app_tz(settings)
        self._catalog: Catalog | None = None
        self._text, self._heard = text, heard
        self._said_days = mentioned_days(text, self.today)
        self._said_ways = mentioned_ways(text)
        self._warned = self._warned_way = self._doubtful = False
        self.state = TurnState()

    def now(self) -> datetime:
        return datetime.now(self._tz)

    @property
    def today(self) -> date:
        return self.now().date()

    async def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = await load_catalog(self._db)
        return self._catalog

    def _dates(self, value: Any) -> list[Range]:
        """The dates asked for, compared with the days the staff wrote."""
        ranges = parse_dates(value, self.today)
        other_day = bool(self._said_days) and not any(
            a <= day <= b for a, b in ranges for day in self._said_days
        )
        self._doubtful = self._doubtful or other_day
        if other_day and not self._warned:
            self._warned = True
            said = ", ".join(day_text(d) for d in sorted(self._said_days))
            raise AssistantError(
                f"Nhân viên nói ngày {said}, nhưng lệnh lại ghi {dates_text(ranges)}. "
                "Sửa ngày rồi gọi lại; nếu chắc chắn đúng thì gọi lại y như cũ."
            )
        return ranges

    def _check_way(self, trips: list[TripRow]) -> None:
        """Staff named one direction: trips going the other way are a mistake."""
        if len(self._said_ways) != 1:
            return
        said = next(iter(self._said_ways))
        wrong = [t for t in trips if t.way and t.way != said]
        if not wrong:
            return
        self._doubtful = True
        if not self._warned_way:
            self._warned_way = True
            names = ", ".join(list(dict.fromkeys(t.route for t in wrong))[:6])
            raise AssistantError(
                f"Nhân viên chỉ nói chiều {WAYS[said]}, nhưng lệnh có {len(wrong)} chuyến chiều "
                f"ngược lại ({names}). Gọi lại với direction={said}."
            )

    def _log(self, text: str) -> None:
        if self._step is not None:
            self._step.log(text)

    async def call(self, name: str, raw_args: Any) -> tuple[str, bool]:
        """(result for the model, whether the turn can end here without it)."""
        self._step = step = self._trace.step("tool", LABELS.get(name, name))
        result, last = await self._call(name, raw_args)
        if result.startswith("LỖI: "):
            step.log(result.removeprefix("LỖI: "))
            step.end("Chưa khớp", ok=False)
        else:
            waits = result.startswith("CHỜ")
            step.end("Chờ xác nhận" if waits else "Đã làm" if name in WRITES else "Xong")
        return result, last

    async def _call(self, name: str, raw_args: Any) -> tuple[str, bool]:
        try:
            args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else raw_args
        except ValueError:
            args = None
        if not isinstance(args, dict):
            return "LỖI: tham số không phải JSON hợp lệ", False
        if asked := _request_text(args):
            self._log(f"Yêu cầu: {asked}")
        try:
            # A failed tool leaves nothing half written behind.
            async with self._db.begin_nested():
                if name in WRITES:
                    return await self._write(name, args), args.get("last_step") is True
                if name == "trip_status":
                    return await self._status(args), False
                if name == "list_rules":
                    return await self._rules(), False
                if name == "undo_last":
                    done = await self._undo_last()
                    self.state.undone += done
                    for summary in done:
                        self._log(f"Đã trả lại: {summary}")
                    # Undoing is often only half of a correction.
                    return "ĐÃ HOÀN TÁC: " + "; ".join(done), args.get("last_step") is True
        except AssistantError as exc:
            return f"LỖI: {exc}", False
        return f"LỖI: không có công cụ {name}", False

    async def _plan_ticket(self, args: dict[str, Any]) -> Plan:
        customer = str(args.get("name") or "").strip()
        if customer:  # "chị Mai" is not tomorrow
            text = self._text.replace(customer, " ")
            self._said_days = mentioned_days(text, self.today)
        ranges = self._dates(args.get("date"))
        if len(ranges) != 1 or ranges[0][0] != ranges[0][1]:
            raise AssistantError("Mỗi vé cần đúng một ngày đi.")
        day = ranges[0][0]
        return await plan_ticket(
            self._db, await self.catalog(), args, day, self.now(), self._heard
        )

    async def _plan(self, name: str, args: dict[str, Any]) -> Plan:
        if name == "issue_ticket":
            return await self._plan_ticket(args)
        catalog = await self.catalog()
        if name == "remove_surcharge":
            return await actions.plan_remove_surcharge(
                self._db, catalog, str(args.get("surcharge") or ""), self.today
            )
        sel = select_trips(catalog, args)
        self._log(f"Tìm thấy {actions.count_text(sel).lower()}")
        self._check_way(sel.trips)
        if name == "set_base_price":
            return await actions.plan_base_price(self._db, catalog, sel, _price_rule(args))
        ranges = self._dates(args.get("dates"))
        self._log(f"Ngày áp dụng: {dates_text(ranges)}")
        if name == "open_trips":
            return await actions.plan_open(self._db, catalog, sel, ranges)
        if name == "close_trips":
            return await actions.plan_close(
                self._db, catalog, sel, ranges, str(args.get("type") or "sold_out"), None
            )
        return await actions.plan_surcharge(
            self._db,
            catalog,
            sel,
            ranges,
            _price_rule(args),
            str(args.get("name") or "").strip() or "Phụ thu",
            str(args.get("replaces") or "").strip() or None,
            self.today,
        )

    async def _write(self, name: str, args: dict[str, Any]) -> str:
        self._doubtful = False
        plan = await self._plan(name, args)
        ask = (
            self._confirm_mode == "always"
            or self._doubtful
            or (self._confirm_mode != "never" and plan.big)
        )
        for warning in plan.card["warnings"]:
            self._log(warning)
        undo = None if ask else await actions.apply(self._db, plan.kind, plan.payload)
        if ask and self._doubtful:
            self._log("Ngày hoặc chiều khác với câu bạn viết, nên cần bạn xác nhận")
        elif ask:
            self._log("Đã tính xong, chưa ghi gì. Cần bạn xác nhận")
        else:
            self._log("Đã ghi vào hệ thống")
        summary = plan.summary if undo is None else actions.done_summary(plan.summary, undo)
        action = AssistantAction(
            message_id=self._message_id,
            user_id=self._user_id,
            kind=plan.kind,
            status="pending" if ask else "applied",
            summary=summary[:600],
            card=plan.card,
            tool_call={"name": name, "arguments": args},
            payload=plan.payload,
            undo=undo,
        )
        self._db.add(action)
        await self._db.flush()
        self.state.actions.append(action)
        if ask:
            return f"CHỜ NHÂN VIÊN XÁC NHẬN: {plan.summary}"
        return f"ĐÃ LÀM: {summary}"

    async def _status(self, args: dict[str, Any]) -> str:
        catalog = await self.catalog()
        sel = select_trips(catalog, args)
        days = self._dates(as_list(args.get("date"))[:1])
        day = days[0][0]
        ids = [t.id for t in sel.trips]
        self._log(f"Đọc giá, vé đã đặt và lịch khoá của {len(ids)} chuyến, {day_text(day)}")
        blocks = await block_map(self._db, ids, day)
        sold = sold_seats()
        booked = {
            i: int(q)
            for i, q in await self._db.execute(
                select(sold.c.trip_id, func.sum(sold.c.quantity))
                .where(sold.c.trip_id.in_(ids), sold.c.booking_date == day)
                .group_by(sold.c.trip_id)
            )
        }
        title = f"Tình trạng {day_text(day)}"
        source = await actions.closures_text(self._db, ids, [(day, day)])
        source = f"\nNguồn khoá: {source}" if source else ""
        if source:
            self._log(source.strip())
        if len(ids) > STATUS_TRIPS:
            return self._status_by_route(title, sel.trips, blocks, booked) + source

        now = self.now()
        rows, lines = [], []
        for t in sel.trips:
            price = await calculate_breakdown(
                self._db,
                route_id=t.route_id,
                trip_id=t.id,
                base_unit_price=t.price,
                travel_date=day,
            )
            left = max(0, t.seats - booked.get(t.id, 0))
            block = blocks.get(t.id)
            if block is not None:
                state = f"đang khoá ({actions.BLOCK_NAMES.get(block.block_type, 'khoá')})"
            elif day == now.date() and t.start <= now.time():
                state = "đã chạy"
            else:
                state = f"còn {left}/{t.seats} chỗ"
            value = f"{money(price['final_unit_price'])}, {state}"
            rows.append({"label": f"{t.route} {t.start:%H:%M} {t.bus}", "value": value})
            lines.append(f"#{t.id} {t.route} {t.start:%H:%M} {t.bus}: {value}")
        self.state.tables.append({"title": title, "rows": rows, "more": 0})
        return title + "\n" + "\n".join(lines) + source

    def _status_by_route(
        self, title: str, trips: list[TripRow], blocks: dict[int, TripBlock], booked: dict[int, int]
    ) -> str:
        groups: dict[int, list[TripRow]] = defaultdict(list)
        for t in trips:
            groups[t.route_id].append(t)
        rows = []
        for group in groups.values():
            closed = sum(t.id in blocks for t in group)
            left = sum(
                max(0, t.seats - booked.get(t.id, 0)) for t in group if t.id not in blocks
            )
            value = f"{len(group)} chuyến, " + (f"khoá {closed}, " if closed else "")
            rows.append({"label": group[0].route, "value": f"{value}còn {left} chỗ"})
        self.state.tables.append(
            {"title": title, "rows": rows[:TABLE_ROWS], "more": max(0, len(rows) - TABLE_ROWS)}
        )
        return title + "\n" + "\n".join(f"{r['label']}: {r['value']}" for r in rows)

    async def _rules(self) -> str:
        catalog = await self.catalog()
        trips = catalog.by_id()
        found = await self._db.scalars(
            select(TripBlock)
            .where(TripBlock.end_date >= self.today)
            .order_by(TripBlock.start_date, TripBlock.id)
        )
        groups: dict[tuple[date, date, str], list[TripBlock]] = defaultdict(list)
        for b in found:
            groups[(max(b.start_date, self.today), b.end_date, b.block_type)].append(b)
        closures = []
        for (start, end, kind), rows in groups.items():
            when = f"{dates_text([(start, end)])}, {actions.BLOCK_NAMES.get(kind, kind)}"
            if any(b.trip_id is None for b in rows):
                closures.append({"label": when, "value": "tất cả chuyến"})
                continue
            wanted = {b.trip_id for b in rows}
            shown = describe([t for i, t in trips.items() if i in wanted], catalog)
            if shown:
                value = "; ".join(f"{r['label']} ({r['value']})" for r in shown[:6])
                more = f"; và {len(shown) - 6} tuyến khác" if len(shown) > 6 else ""
                closures.append({"label": when, "value": value + more})
        self._log(f"{len(closures)} đợt khoá từ hôm nay")
        surcharges = []
        for rule in await actions.live_surcharges(self._db, self.today):
            lines = await actions.surcharge_lines(self._db, rule, catalog)
            value = "; ".join(f"{r['label']} {r['value']}" for r in lines[:6])
            more = f"; và {len(lines) - 6} dòng khác" if len(lines) > 6 else ""
            when = dates_text([(rule.start_date, rule.end_date)])
            surcharges.append({"label": f"#{rule.id} {rule.name}, {when}", "value": value + more})
        self._log(f"{len(surcharges)} phụ thu đang áp dụng")
        out = []
        for title, rows in (("Lịch khoá", closures), ("Phụ thu", surcharges)):
            self.state.tables.append(
                {"title": title, "rows": rows[:TABLE_ROWS], "more": max(0, len(rows) - TABLE_ROWS)}
            )
            text = "\n".join(f"{r['label']}: {r['value']}" for r in rows[:TABLE_ROWS])
            out.append(f"{title}:\n{text or 'không có'}")
        return "\n".join(out)
