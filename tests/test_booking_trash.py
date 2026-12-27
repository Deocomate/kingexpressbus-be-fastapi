"""Booking trash: soft delete frees seats, restore returns the old status."""

from __future__ import annotations

from datetime import time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.application.booking import booking_trash
from app.application.booking.booking_shared import BookingError, _utcnow
from app.core.config import Settings

SETTINGS = Settings(_env_file=None)


def _booking(**overrides):
    base = {
        "id": 7,
        "trip_id": 3,
        "booking_date": (_utcnow() + timedelta(days=3)).date(),
        "quantity": 1,
        "extra_tickets": [],
        "status": "pending",
        "payment_method": "cash_on_pickup",
        "payment_status": "unpaid",
        "confirmed_at": None,
        "payment_deadline_at": None,
        "payment_reminder_sent_at": None,
        "deleted_at": None,
        "deleted_by": None,
        "deleted_from_status": None,
        "updated_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_trash_cancels_and_remembers_status() -> None:
    a, b = _booking(id=1, status="confirmed"), _booking(id=2)
    result = MagicMock()
    result.scalars.return_value.all.return_value = [a, b]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    count = await booking_trash.trash_bookings(db, [1, 2], deleted_by="Thảo")
    assert count == 2
    assert a.status == "cancelled" and a.deleted_from_status == "confirmed"
    assert a.deleted_at is not None and a.deleted_by == "Thảo"


def _db_for_untrash(booking, *, seats=30, booked=0):
    booking_result = MagicMock()
    booking_result.scalar_one_or_none.return_value = booking
    trip_result = MagicMock()
    trip_result.one_or_none.return_value = SimpleNamespace(seat_count=seats, is_active=True)
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[booking_result, trip_result])
    # start_time, block_type, booked qty (main, extras), start_time (deadline)
    db.scalar = AsyncMock(side_effect=[time(7, 0), None, booked, 0, time(7, 0)])
    return db


@pytest.mark.asyncio
async def test_untrash_returns_previous_status() -> None:
    booking = _booking(
        status="cancelled", deleted_at=_utcnow(), deleted_from_status="pending"
    )
    await booking_trash.untrash_booking(
        _db_for_untrash(booking), 7, settings=SETTINGS
    )
    assert booking.status == "pending"
    assert booking.deleted_at is None and booking.deleted_from_status is None


@pytest.mark.asyncio
async def test_untrash_confirmed_transfer_gets_fresh_deadline() -> None:
    booking = _booking(
        status="cancelled",
        deleted_at=_utcnow(),
        deleted_from_status="confirmed",
        payment_method="online_banking",
        confirmed_at=_utcnow() - timedelta(days=1),
    )
    await booking_trash.untrash_booking(
        _db_for_untrash(booking), 7, settings=SETTINGS
    )
    assert booking.status == "confirmed"
    assert booking.payment_deadline_at > _utcnow()


@pytest.mark.asyncio
async def test_untrash_needs_seats() -> None:
    booking = _booking(
        status="cancelled", deleted_at=_utcnow(), deleted_from_status="pending"
    )
    with pytest.raises(BookingError):
        await booking_trash.untrash_booking(
            _db_for_untrash(booking, seats=10, booked=10), 7, settings=SETTINGS
        )


@pytest.mark.asyncio
async def test_untrash_rejects_live_booking() -> None:
    result = MagicMock()
    result.scalar_one_or_none.return_value = _booking()
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    with pytest.raises(BookingError):
        await booking_trash.untrash_booking(db, 7, settings=SETTINGS)
