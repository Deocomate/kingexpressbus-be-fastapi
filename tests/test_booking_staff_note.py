"""Admin follow-up: "<name> đã liên hệ" stamp and internal note."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.application.booking import booking_staff_note
from app.application.booking.booking_shared import BookingError
from app.presentation.schemas.booking import BookingStaffNoteIn


def _booking(**overrides):
    base = {
        "id": 7,
        "staff_note": None,
        "contacted_by": None,
        "contacted_at": None,
        "updated_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _db_with(booking):
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_mark_contacted_stamps_name_and_time() -> None:
    booking = _booking()
    await booking_staff_note.update_staff_note(_db_with(booking), 7, contacted_by=" Thảo ")
    assert booking.contacted_by == "Thảo"
    assert booking.contacted_at is not None
    assert booking.staff_note is None


@pytest.mark.asyncio
async def test_same_name_keeps_original_time() -> None:
    first = datetime(2026, 12, 20, 10, 0)
    booking = _booking(contacted_by="Long", contacted_at=first)
    await booking_staff_note.update_staff_note(
        _db_with(booking), 7, contacted_by="Long", staff_note="Khách hẹn đón 17:30"
    )
    assert booking.contacted_at == first
    assert booking.staff_note == "Khách hẹn đón 17:30"


@pytest.mark.asyncio
async def test_clear_contacted_and_note_only_when_sent() -> None:
    booking = _booking(
        contacted_by="Long", contacted_at=datetime(2026, 12, 20), staff_note="x"
    )
    await booking_staff_note.update_staff_note(_db_with(booking), 7, contacted_by=None)
    assert booking.contacted_by is None and booking.contacted_at is None
    assert booking.staff_note == "x"


@pytest.mark.asyncio
async def test_missing_booking_404() -> None:
    with pytest.raises(BookingError) as exc:
        await booking_staff_note.update_staff_note(_db_with(None), 7, staff_note="x")
    assert exc.value.status_code == 404


def test_schema_distinguishes_unset_from_null() -> None:
    assert BookingStaffNoteIn(staff_note="a").model_dump(exclude_unset=True) == {
        "staff_note": "a"
    }
    assert BookingStaffNoteIn(contacted_by=None).model_dump(exclude_unset=True) == {
        "contacted_by": None
    }


def test_contacted_at_serialized_as_utc() -> None:
    from app.presentation.schemas.booking import AdminBookingOut

    validator = AdminBookingOut._naive_utc
    out = validator(datetime(2026, 12, 20, 12, 27))
    assert out is not None and out.utcoffset().total_seconds() == 0


def test_booked_on_filter_uses_vietnam_days() -> None:
    from datetime import date

    from app.application.booking.booking_admin_query import _vn_day_start_utc

    # 20/12 in Vietnam starts at 19/12 17:00 UTC.
    assert _vn_day_start_utc(date(2026, 12, 20)) == datetime(2026, 12, 19, 17, 0)
