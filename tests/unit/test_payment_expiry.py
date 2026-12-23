"""Bank-transfer payment deadline: overdue detection, auto-cancel, expiry mail."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.application.booking import booking_notes as notes
from app.application.booking import payment_expiry
from app.application.booking.booking_shared import _utcnow
from app.core.config import Settings
from app.infrastructure.mail.mail_templates import render_booking_mail
from app.infrastructure.payments import sepay as sepay_svc

SETTINGS = Settings(
    _env_file=None,
    sepay_bank_name="MBBank",
    sepay_bank_account="0123456789",
    sepay_webhook_api_key="hook-key",
)


def _booking(minutes_ago: float | None = 5, **overrides):
    base = dict(
        id=7,
        booking_code="ABCDEFGH12345678",
        total_price=100000,
        status="confirmed",
        payment_method="online_banking",
        payment_status="unpaid",
        confirmed_at=None if minutes_ago is None else _utcnow() - timedelta(minutes=minutes_ago),
        notes=None,
        updated_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_default_timeout_is_15_minutes() -> None:
    assert SETTINGS.sepay_payment_timeout_minutes == 15


def test_deadline_only_for_unpaid_confirmed_transfer() -> None:
    booking = _booking(minutes_ago=0)
    deadline = payment_expiry.payment_deadline(booking, SETTINGS)
    assert deadline == booking.confirmed_at + timedelta(minutes=15)
    assert payment_expiry.payment_deadline(_booking(payment_status="paid"), SETTINGS) is None
    assert payment_expiry.payment_deadline(_booking(payment_method="cash_on_pickup"), SETTINGS) is None
    assert payment_expiry.payment_deadline(_booking(status="pending"), SETTINGS) is None
    assert payment_expiry.payment_deadline(_booking(minutes_ago=None), SETTINGS) is None


def test_overdue_after_timeout() -> None:
    assert not payment_expiry.is_overdue(_booking(minutes_ago=14), SETTINGS)
    assert payment_expiry.is_overdue(_booking(minutes_ago=16), SETTINGS)


def test_checkout_info_exposes_utc_deadline() -> None:
    booking = _booking(minutes_ago=1)
    info = sepay_svc.checkout_info(booking, SETTINGS)  # type: ignore[arg-type]
    assert info["expires_at"].tzinfo is not None
    assert info["expires_at"].replace(tzinfo=None) == booking.confirmed_at + timedelta(minutes=15)


@pytest.mark.asyncio
async def test_expire_cancels_and_notes_once() -> None:
    booking = _booking(minutes_ago=20)
    result = MagicMock()
    result.scalars.return_value.all.return_value = [booking]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    ids = await payment_expiry.expire_overdue_payments(db, SETTINGS)
    assert ids == [7]
    assert booking.status == "cancelled"
    assert notes.NOTE_PAYMENT_EXPIRED_PREFIX in booking.notes
    assert payment_expiry.is_payment_expired(booking)
    db.flush.assert_awaited()


@pytest.mark.asyncio
async def test_expire_nothing_due_skips_flush() -> None:
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    assert await payment_expiry.expire_overdue_payments(db, SETTINGS) == []
    db.flush.assert_not_awaited()


def test_attach_payment_state() -> None:
    waiting = _booking(minutes_ago=2)
    expired = _booking(
        status="cancelled", notes=f"{notes.NOTE_PAYMENT_EXPIRED_PREFIX}Quá 15 phút"
    )
    payment_expiry.attach_payment_state([waiting, expired], SETTINGS)
    assert waiting.payment_expires_at is not None and not waiting.payment_expired
    assert expired.payment_expires_at is None and expired.payment_expired


@pytest.mark.asyncio
async def test_webhook_after_cancel_flags_refund() -> None:
    booking = _booking(status="cancelled", payment_transaction_id=None, payment_log=None)
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    payload = {
        "id": 555,
        "transferType": "in",
        "accountNumber": "0123456789",
        "content": "KEBABCDEFGH12345678",
        "transferAmount": 100000,
    }
    status, body, paid_id = await sepay_svc.handle_sepay_webhook(
        db, payload=payload, authorization="Apikey hook-key", settings=SETTINGS
    )
    assert (status, body, paid_id) == (200, {"success": True}, None)
    assert booking.payment_status == "unpaid"
    assert "kiểm tra hoàn tiền" in booking.notes


def _mail_details(**overrides):
    base = dict(
        customer_display="Nguyen Van A - 0900000000",
        booking_code="ABCDEFGH12345678",
        route_name="Hà Nội - Sapa",
        booking_date_display="14/12/2026",
        start_time="07:00",
        quantity_label="1 vé",
        total_price_display="100,000đ",
        payment_method_label="Chuyển khoản ngân hàng / Bank transfer",
        payment_status="unpaid",
        payment_timeout_minutes=15,
        payment_deadline_display="07:15 14/12/2026",
        web_phone="0912345678",
        zalo_url="https://zalo.me/0912345678",
        website_url="https://kingexpressbus.com",
        payment_url="https://kingexpressbus.com/dat-ve/chuyen-huong-sepay/ABCDEFGH12345678",
        qr_url="",
    )
    base.update(overrides)
    return base


def test_payment_request_mail_states_deadline() -> None:
    _subject, html = render_booking_mail("payment_request", _mail_details())
    assert "15 phút" in html and "07:15 14/12/2026" in html


def test_payment_expired_mail() -> None:
    subject, html = render_booking_mail("payment_expired", _mail_details())
    assert "Quá thời gian thanh toán" in subject
    assert "tự động bị hủy" in html and "0912345678" in html


# --- 6h / 2h deadline, cap before departure, reminder -----------------------

from datetime import date, datetime, time


def _at(hour: int, minute: int = 0, day: int = 20) -> datetime:
    return datetime(2026, 12, day, hour, minute)


# 03:00 UTC = 10:00 in Vietnam, inside working hours.
def test_far_trip_gets_six_hours() -> None:
    confirmed = _at(3)
    deadline = payment_expiry.compute_payment_deadline(confirmed, _at(3, day=23), SETTINGS)
    assert deadline == confirmed + timedelta(hours=6)


def test_trip_within_a_day_gets_two_hours() -> None:
    confirmed = _at(3)
    deadline = payment_expiry.compute_payment_deadline(confirmed, _at(20), SETTINGS)
    assert deadline == confirmed + timedelta(hours=2)


def test_deadline_capped_one_hour_before_departure() -> None:
    confirmed = _at(3)
    deadline = payment_expiry.compute_payment_deadline(confirmed, _at(4, 45), SETTINGS)
    assert deadline == _at(3, 45)


@pytest.mark.parametrize(
    ("confirmed", "expected"),
    [
        (_at(1, 59), _at(5)),  # 08:59 -> 12:00 the same day
        (_at(2), _at(8)),  # 09:00: normal 6h
        (_at(9, 59), _at(15, 59)),  # 16:59: normal 6h
        (_at(10), _at(5, day=21)),  # 17:00 -> 12:00 the next day
        (_at(15), _at(5, day=21)),  # 22:00 -> 12:00 the next day
        (_at(18), _at(5, day=21)),  # 01:00 on the 21st -> 12:00 on the 21st
    ],
)
def test_off_hours_confirmation_lasts_until_noon(confirmed, expected) -> None:
    deadline = payment_expiry.compute_payment_deadline(confirmed, _at(3, day=25), SETTINGS)
    assert deadline == expected


def test_off_hours_deadline_still_before_departure() -> None:
    # Confirmed 22:00, trip at 07:00 the next morning: pay before 06:00.
    deadline = payment_expiry.compute_payment_deadline(_at(15), _at(0, day=21), SETTINGS)
    assert deadline == _at(23)


def test_deadline_never_shorter_than_30_minutes() -> None:
    confirmed = _at(3)
    deadline = payment_expiry.compute_payment_deadline(confirmed, _at(3, 40), SETTINGS)
    assert deadline == confirmed + timedelta(minutes=30)


def test_departure_uses_app_timezone() -> None:
    # 18:00 in Vietnam (UTC+7) is 11:00 UTC.
    assert payment_expiry.departure_utc(date(2026, 12, 20), time(18, 0), SETTINGS) == _at(11)


def test_stored_deadline_wins_over_legacy_timeout() -> None:
    booking = _booking(minutes_ago=30)
    booking.payment_deadline_at = booking.confirmed_at + timedelta(hours=6)
    assert not payment_expiry.is_overdue(booking, SETTINGS)
    assert payment_expiry.payment_window(booking, SETTINGS) == timedelta(hours=6)


def test_reminder_lead() -> None:
    assert payment_expiry.reminder_lead(timedelta(hours=6)) == timedelta(hours=1)
    assert payment_expiry.reminder_lead(timedelta(hours=2)) == timedelta(minutes=30)
    assert payment_expiry.reminder_lead(timedelta(minutes=30)) is None


def test_format_duration() -> None:
    assert payment_expiry.format_duration(timedelta(hours=6)) == "6 giờ"
    assert payment_expiry.format_duration(timedelta(minutes=90)) == "1 giờ 30 phút"
    assert payment_expiry.format_duration(timedelta(minutes=45), "en") == "45 minutes"


@pytest.mark.asyncio
async def test_reminder_due_only_inside_lead() -> None:
    now = _utcnow()
    due = _booking(minutes_ago=5 * 60 + 10, payment_reminder_sent_at=None)
    due.payment_deadline_at = due.confirmed_at + timedelta(hours=6)  # 50 min left
    early = _booking(minutes_ago=60, payment_reminder_sent_at=None)
    early.payment_deadline_at = now + timedelta(minutes=59)  # 2h window, lead 30m
    result = MagicMock()
    result.scalars.return_value.all.return_value = [due, early]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    ids = await payment_expiry.due_payment_reminders(db, SETTINGS)
    assert ids == [7]
    assert due.payment_reminder_sent_at is not None
    assert early.payment_reminder_sent_at is None


def test_payment_reminder_mail() -> None:
    subject, html = render_booking_mail(
        "payment_reminder",
        _mail_details(payment_deadline_time="07:15", payment_time_left_display="50 phút"),
    )
    assert "07:15" in subject
    assert "giữ chỗ" in html and "50 phút" in html


def test_payment_request_mail_states_window() -> None:
    _subject, html = render_booking_mail(
        "payment_request", _mail_details(payment_window_display="6 giờ")
    )
    assert "6 giờ" in html
