"""Restore a cancelled (e.g. payment-expired) booking to held."""

from __future__ import annotations

from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.application.booking import booking_notes as notes
from app.application.booking import booking_restore, payment_expiry
from app.application.booking.booking_shared import BookingError, _utcnow
from app.core.config import Settings

SETTINGS = Settings(_env_file=None)


def _booking(**overrides):
    base = {
        "id": 7,
        "trip_id": 3,
        "booking_date": (_utcnow() + timedelta(days=3)).date(),
        "quantity": 2,
        "extra_tickets": [],
        "status": "cancelled",
        "payment_method": "online_banking",
        "payment_status": "unpaid",
        "confirmed_at": _utcnow() - timedelta(hours=7),
        "payment_deadline_at": _utcnow() - timedelta(hours=1),
        "payment_reminder_sent_at": _utcnow() - timedelta(hours=2),
        "notes": f"{notes.NOTE_PAYMENT_EXPIRED_PREFIX}Quá hạn",
        "updated_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _db(booking, *, seats=30, booked=0, start=time(11, 0), active=True):
    booking_result = MagicMock()
    booking_result.scalar_one_or_none.return_value = booking
    trip_result = MagicMock()
    trip_result.one_or_none.return_value = SimpleNamespace(seat_count=seats, is_active=active)
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[booking_result, trip_result])
    # start_time, block_type, booked qty (main, extras), start_time (deadline)
    db.scalar = AsyncMock(side_effect=[start, None, booked, 0, start])
    return db


@pytest.mark.asyncio
async def test_restore_transfer_gets_fresh_deadline_and_payment_email() -> None:
    booking = _booking()
    result = await booking_restore.restore_booking(
        _db(booking), 7, mode="transfer", settings=SETTINGS
    )
    assert booking.status == "confirmed"
    assert booking.payment_method == "online_banking"
    # Fresh deadline whatever the time of day (6h, or the next noon off-hours).
    assert booking.payment_deadline_at > _utcnow() + timedelta(hours=2)
    assert booking.payment_reminder_sent_at is None
    assert result.email_action == "payment_request"
    assert not payment_expiry.is_payment_expired(booking)
    assert not payment_expiry.is_overdue(booking, SETTINGS)


@pytest.mark.asyncio
async def test_restore_cash_has_no_deadline() -> None:
    booking = _booking()
    result = await booking_restore.restore_booking(
        _db(booking), 7, mode="cash", settings=SETTINGS
    )
    assert booking.payment_method == "cash_on_pickup"
    assert booking.payment_deadline_at is None
    assert payment_expiry.payment_deadline(booking, SETTINGS) is None
    assert result.email_action == "approval"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["cash_on_pickup", "online_banking"])
@pytest.mark.parametrize("mode", ["transfer", "cash"])
async def test_restore_paid_keeps_method_and_has_no_deadline(method, mode) -> None:
    # Booked as "pay at the office", then paid by transfer: must be restorable.
    booking = _booking(payment_method=method, payment_status="paid")
    result = await booking_restore.restore_booking(
        _db(booking), 7, mode=mode, settings=SETTINGS
    )
    assert booking.status == "confirmed"
    assert booking.payment_status == "paid"
    assert booking.payment_method == method
    assert payment_expiry.payment_deadline(booking, SETTINGS) is None
    assert not payment_expiry.is_overdue(booking, SETTINGS)
    assert "đã thanh toán" in booking.notes
    assert result.email_action == "approval"


@pytest.mark.asyncio
async def test_restore_unpaid_cash_booking_rejects_transfer_mode() -> None:
    with pytest.raises(BookingError) as exc:
        await booking_restore.restore_booking(
            _db(_booking(payment_method="cash_on_pickup")),
            7,
            mode="transfer",
            settings=SETTINGS,
        )
    assert "chuyển khoản" in exc.value.message


@pytest.mark.asyncio
async def test_restore_needs_free_seats() -> None:
    with pytest.raises(BookingError) as exc:
        await booking_restore.restore_booking(
            _db(_booking(), seats=30, booked=29), 7, mode="transfer", settings=SETTINGS
        )
    assert "Không đủ chỗ" in exc.value.message


@pytest.mark.asyncio
async def test_restore_rejects_departed_trip() -> None:
    booking = _booking(booking_date=date(2020, 1, 1))
    with pytest.raises(BookingError) as exc:
        await booking_restore.restore_booking(
            _db(booking), 7, mode="transfer", settings=SETTINGS
        )
    assert "khởi hành" in exc.value.message


@pytest.mark.asyncio
async def test_restore_only_cancelled() -> None:
    with pytest.raises(BookingError):
        await booking_restore.restore_booking(
            _db(_booking(status="confirmed")), 7, mode="transfer", settings=SETTINGS
        )
