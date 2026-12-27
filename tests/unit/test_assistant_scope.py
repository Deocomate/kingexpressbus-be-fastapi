"""Staff assistant: which trips and days a request means. No database."""

from __future__ import annotations

from datetime import date, time

import pytest

from app.application.assistant import prompt
from app.application.assistant.actions import PriceRule
from app.application.assistant.scope import (
    AssistantError,
    Catalog,
    TripRow,
    dates_text,
    describe,
    mentioned_days,
    parse_dates,
    select_trips,
    subtract,
)

TODAY = date(2026, 12, 27)
CITIES = {1: "Hà Nội", 2: "Sapa", 3: "Mai Châu"}


def _trip(id_, route_id, route, start, end, at, bus="Sleeper"):
    return TripRow(id_, route_id, route, start, end, at, bus, 40, 250_000)


CATALOG = Catalog(
    trips=[
        _trip(1, 10, "Hà Nội - Sapa", 1, 2, time(7)),
        _trip(2, 10, "Hà Nội - Sapa", 1, 2, time(22)),
        _trip(3, 10, "Hà Nội - Sapa", 1, 2, time(22), "VIP 22 cabin double"),
        _trip(4, 20, "Sapa - Hà Nội", 2, 1, time(1, 30)),
        _trip(5, 20, "Sapa - Hà Nội", 2, 1, time(22, 30)),
        _trip(6, 30, "Hà Nội - Mai Châu", 1, 3, time(8)),
    ],
    cities=CITIES,
    route_sizes={10: 3, 20: 2, 30: 1},
)


def _ids(**args) -> list[int]:
    return [t.id for t in select_trips(CATALOG, args).trips]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"routes": ["Hà Nội - Sapa"]}, [1, 2, 3]),
        ({"routes": ["ha noi - sa pa", "Sapa → Hà Nội"]}, [1, 2, 3, 4, 5]),
        ({"routes": "Hà Nội - *"}, [1, 2, 3, 6]),
        ({"routes": ["* - Hà Nội"]}, [4, 5]),
        ({"routes": ["*"], "except_routes": ["Hà Nội - Sapa"]}, [4, 5, 6]),
        ({"routes": ["#5"]}, [5]),
        ({"routes": ["Hà Nội - Sapa"], "times": ["22:00"]}, [2, 3]),
        ({"routes": ["Hà Nội - Sapa"], "times": ["22h"], "bus": ["cabin"]}, [3]),
        ({"routes": ["*"], "times": ["21:00-03:59"]}, [2, 3, 4, 5]),  # over midnight
        ({"routes": ["*"], "times": ["18:00-24:00"]}, [2, 3, 5]),
    ],
)
def test_select_trips(args, expected) -> None:
    assert _ids(**args) == expected


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({}, "Thiếu tuyến"),  # never "every trip" by accident
        ({"routes": []}, "Thiếu tuyến"),
        ({"routes": ["Sài Gòn - Đà Lạt"]}, "Các điểm: Hà Nội"),
        ({"routes": ["Mai Châu - Sapa"]}, "Không có chuyến nào"),
        ({"routes": ["Hà Nội - Sapa"], "times": ["21:00"]}, "07:00, 22:00"),
        ({"routes": ["Hà Nội - Sapa"], "times": ["22:00", "9h"]}, "Không có chuyến lúc 9h"),
        ({"routes": ["Hà Nội - Sapa"], "bus": ["limousine"]}, "Đang có: Sleeper"),
        ({"routes": ["#99"]}, "#99"),
    ],
)
def test_no_match_lists_the_choices(args, message) -> None:
    with pytest.raises(AssistantError, match=message):
        select_trips(CATALOG, args)


def test_everything_only_without_a_filter() -> None:
    assert select_trips(CATALOG, {"routes": ["*"]}).everything
    assert not select_trips(CATALOG, {"routes": ["*"], "times": ["00:00-23:59"]}).everything
    assert not select_trips(CATALOG, {"routes": ["Hà Nội - Sapa"]}).everything


def test_describe_names_whole_routes_and_single_trips() -> None:
    rows = describe(select_trips(CATALOG, {"routes": ["*"], "bus": ["Sleeper"]}).trips, CATALOG)
    assert rows == [
        {"label": "Hà Nội - Sapa", "value": "07:00 Sleeper, 22:00 Sleeper"},
        {"label": "Sapa - Hà Nội", "value": "cả 2 chuyến"},
        {"label": "Hà Nội - Mai Châu", "value": "08:00 (1 chuyến)"},
    ]


def test_parse_dates_merges_and_drops_past_days() -> None:
    got = parse_dates(["2026-12-31..2027-01-02", "2026-12-20..2026-12-28", "2027-01-03"], TODAY)
    assert got == [(TODAY, date(2026, 12, 28)), (date(2026, 12, 31), date(2027, 1, 3))]
    assert dates_text(got) == "27/12 đến 28/12/2026 (2 ngày), 31/12 đến 03/01/2027 (4 ngày)"


@pytest.mark.parametrize("bad", [[], ["2026-01-01"], ["1/1"], ["2027-01-02..2027-01-01"], ["2036-01-01"]])
def test_parse_dates_rejects(bad) -> None:
    with pytest.raises(AssistantError):
        parse_dates(bad, TODAY)


def test_subtract() -> None:
    def d(n: int) -> date:
        return date(2027, 1, n)

    assert subtract((d(1), d(10)), [(d(3), d(4)), (d(9), d(12))]) == [(d(1), d(2)), (d(5), d(8))]
    assert subtract((d(1), d(10)), [(d(1), d(10))]) == []
    assert subtract((d(1), d(2)), [(d(5), d(6))]) == [(d(1), d(2))]


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("khoá hết ngày mai", ["2026-12-28"]),
        ("Mai Châu ngày 30/12", ["2026-12-30"]),  # the city, not tomorrow
        ("tối nay và 2/1", ["2026-12-27", "2027-01-02"]),
        ("từ 28 tết tới mùng 5", []),
        ("29/2", []),
    ],
)
def test_mentioned_days(text, days) -> None:
    assert sorted(d.isoformat() for d in mentioned_days(text, TODAY)) == days


def test_price_rule() -> None:
    assert PriceRule(amount=50_000).new_price(250_000) == 300_000
    assert PriceRule(price=650_000).new_price(250_000) == 650_000
    assert PriceRule(percent=15).new_price(250_000) == 290_000  # 287.500 rounded


def test_tet_calendar_has_no_30th_in_a_short_month() -> None:
    text = prompt._tet_days(TODAY)
    assert text.startswith("Tết 2027:")
    assert "28 Tết 02-04" in text and "mùng 1 02-06" in text
    assert "there is no 30 Tết" in text
    assert "30 Tết (giao thừa) 01-30" in prompt._tet_days(date(2032, 12, 1))
    assert "Tết 2028" in prompt._tet_days(date(2027, 3, 1))


def test_system_prompt_is_the_same_all_day() -> None:
    text = prompt.system_prompt(CATALOG, TODAY)
    assert "ngày mai = T2 2026-12-28" in text
    assert "Hà Nội, Sapa, Mai Châu" in text
    assert "Hà Nội - Sapa 2" not in text  # trips are resolved here, not by the model
