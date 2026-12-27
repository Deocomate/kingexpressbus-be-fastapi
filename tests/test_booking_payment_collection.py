"""Admin-recorded payment collection: paid/unpaid, actual amount, cash vs transfer."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.application.booking import booking_payment
from app.application.booking.booking_shared import BookingError
from app.infrastructure.mail.mail_formatters import payment_method_label
from app.main import app
from app.presentation.schemas.booking import BookingPaymentUpdateIn


def _booking(**overrides):
    base = dict(
        id=7,
        total_price=500_000,
        payment_method="online_banking",
        payment_status="unpaid",
        paid_amount=None,
        paid_via=None,
        paid_at=None,
        payment_note=None,
        updated_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _db_with(booking) -> AsyncMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_qr_booking_paid_in_cash_with_discount() -> None:
    booking = _booking()
    await booking_payment.update_booking_payment(
        _db_with(booking),
        7,
        payment_status="paid",
        paid_amount=450_000,
        paid_via="cash",
        payment_note=" giảm 50k <b>",
    )
    assert booking.payment_status == "paid"
    assert booking.paid_amount == 450_000
    assert booking.paid_via == "cash"
    assert booking.paid_at is not None
    assert booking.payment_note == "giảm 50k b"
    assert booking.payment_method == "online_banking"  # customer's choice kept


@pytest.mark.asyncio
async def test_paid_defaults_to_full_amount_and_method() -> None:
    booking = _booking(payment_method="cash_on_pickup")
    await booking_payment.update_booking_payment(
        _db_with(booking), 7, payment_status="paid"
    )
    assert booking.paid_amount == 500_000
    assert booking.paid_via == "cash"


@pytest.mark.asyncio
async def test_amount_above_total_allowed() -> None:
    booking = _booking()
    await booking_payment.update_booking_payment(
        _db_with(booking), 7, payment_status="paid", paid_amount=600_000
    )
    assert booking.paid_amount == 600_000
    assert booking.total_price == 500_000


@pytest.mark.asyncio
async def test_mark_unpaid_clears_record() -> None:
    booking = _booking(
        payment_status="paid", paid_amount=400_000, paid_via="cash", paid_at=1
    )
    await booking_payment.update_booking_payment(
        _db_with(booking), 7, payment_status="unpaid"
    )
    assert booking.payment_status == "unpaid"
    assert (booking.paid_amount, booking.paid_via, booking.paid_at) == (
        None,
        None,
        None,
    )


@pytest.mark.asyncio
async def test_missing_booking_404() -> None:
    with pytest.raises(BookingError) as exc:
        await booking_payment.update_booking_payment(
            _db_with(None), 7, payment_status="paid"
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_collected_by_another_office_keeps_note() -> None:
    body = BookingPaymentUpdateIn(
        payment_status="paid", paid_via="partner_office", payment_note="VP Sa Pa thu hộ"
    )
    booking = _booking()
    await booking_payment.update_booking_payment(
        _db_with(booking), 7, **body.model_dump()
    )
    assert booking.paid_via == "partner_office"
    assert booking.payment_note == "VP Sa Pa thu hộ"
    assert payment_method_label(booking.paid_via) == "Thu tại văn phòng / Paid at office"


def test_schema_rejects_negative_amount_and_bad_via() -> None:
    with pytest.raises(ValidationError):
        BookingPaymentUpdateIn(payment_status="paid", paid_amount=-1)
    with pytest.raises(ValidationError):
        BookingPaymentUpdateIn(payment_status="paid", paid_via="crypto")


def test_payment_endpoint_requires_admin() -> None:
    res = TestClient(app).patch(
        "/api/v1/admin/bookings/1/payment", json={"payment_status": "paid"}
    )
    assert res.status_code in (401, 403)
