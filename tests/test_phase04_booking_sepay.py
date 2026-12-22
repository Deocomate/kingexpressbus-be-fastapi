"""Phase 4: booking, SePay, signed URLs, mail, rate limits (mostly no DB)."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.application.booking import booking_creation
from app.application.booking import booking_notes as notes
from app.application.booking.pricing import _reason_label
from app.core.config import Settings
from app.core.rate_limit import RateLimiter
from app.infrastructure.mail.mail import send_booking_mail
from app.infrastructure.mail.mail_sender import RecordingMailSender, set_mail_sender
from app.infrastructure.payments import sepay as sepay_svc
from app.infrastructure.storage import signed_urls
from app.main import app

client = TestClient(app)


# --- SePay bank transfer (my.sepay.vn) checkout ---

SEPAY = Settings(
    sepay_bank_name="MBBank",
    sepay_bank_account="0123456789",
    sepay_account_name="KING EXPRESS BUS",
    sepay_webhook_api_key="hook-key",
    frontend_base_url="http://localhost:3000",
)
AUTH = "Apikey hook-key"


def _online_booking(**overrides):
    base = dict(
        id=4,
        booking_code="ABCDEFGH12345678",
        total_price=100000,
        status="confirmed",
        payment_method="online_banking",
        payment_status="unpaid",
        payment_transaction_id=None,
        payment_log=None,
        notes=None,
        updated_at=None,
        confirmed_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _db_with(booking) -> AsyncMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    return db


def _transfer(**overrides):
    base = {
        "id": 92704,
        "gateway": "MBBank",
        "transactionDate": "2026-12-11 11:08:33",
        "accountNumber": "0123456789",
        "subAccount": "",
        "code": None,
        "content": "KEBABCDEFGH12345678 chuyen tien",
        "transferType": "in",
        "description": "NGUYEN VAN A chuyen tien",
        "transferAmount": 100000,
        "referenceCode": "FT24012345678",
    }
    base.update(overrides)
    return base


def test_sepay_enabled_requires_bank_and_key() -> None:
    assert SEPAY.sepay_enabled
    assert not Settings().sepay_enabled
    assert not Settings(sepay_bank_name="MB", sepay_bank_account="1").sepay_enabled


def test_sepay_checkout_requires_confirmed() -> None:
    with pytest.raises(PermissionError):
        sepay_svc.checkout_info(_online_booking(status="pending"), SEPAY)  # type: ignore[arg-type]


def test_sepay_checkout_requires_configuration() -> None:
    with pytest.raises(PermissionError):
        sepay_svc.checkout_info(_online_booking(), Settings())  # type: ignore[arg-type]


def test_sepay_checkout_info_confirmed() -> None:
    info = sepay_svc.checkout_info(_online_booking(total_price=250000), SEPAY)  # type: ignore[arg-type]
    assert info["transfer_content"] == "KEBABCDEFGH12345678"
    assert info["amount"] == 250000
    assert info["account_number"] == "0123456789"
    assert info["qr_url"].startswith("https://qr.sepay.vn/img?")
    assert "amount=250000" in info["qr_url"]
    assert "des=KEBABCDEFGH12345678" in info["qr_url"]


def test_vietinbank_memo_contains_sevqr() -> None:
    settings = Settings(sepay_bank_name="VietinBank")
    assert sepay_svc.transfer_content("ABCDEFGH12345678", settings) == (
        "SEVQR KEBABCDEFGH12345678"
    )


def test_extract_booking_codes_tolerates_bank_formatting() -> None:
    payload = {"content": "MBVCB.123.keb-abcdefgh-12345678.CT tu 0123"}
    assert sepay_svc.extract_booking_codes(payload, "KEB") == ["ABCDEFGH12345678"]
    assert sepay_svc.extract_booking_codes({"content": "chuyen tien"}, "KEB") == []


def test_extract_booking_codes_accepts_short_web_codes() -> None:
    for memo in (
        "KEBWEB01234567",
        "SEVQR KEBWEB01234567 chuyen tien",
        "MBVCB.123.keb-web-01234567.CT tu 0123456789",
    ):
        assert sepay_svc.extract_booking_codes({"content": memo}, "KEB") == ["WEB01234567"]


@pytest.mark.asyncio
async def test_generated_code_is_short_and_matched_by_sepay() -> None:
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=0)
    code = await booking_creation._generate_booking_code(db)
    assert re.fullmatch(r"WEB[0-9]{8}", code)
    memo = sepay_svc.transfer_content(code, SEPAY)
    assert sepay_svc.extract_booking_codes({"content": memo}, "KEB") == [code]


@pytest.mark.asyncio
async def test_guessing_booking_codes_is_blocked(monkeypatch) -> None:
    from app.core.rate_limit import rate_limiter
    from app.presentation.api.v1.bookings import payment_routes

    rate_limiter._hits.clear()
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(payment_routes.booking_query, "get_booking_by_code", lookup)
    request = SimpleNamespace(headers={}, client=SimpleNamespace(host="203.0.113.9"))
    try:
        for _ in range(20):
            out = await payment_routes.payment_status("WEB00000000", request, None, SEPAY)
            assert out.found is False
        with pytest.raises(HTTPException) as exc:
            await payment_routes.payment_status("WEB00000001", request, None, SEPAY)
        assert exc.value.status_code == 429
        assert lookup.await_count == 20
    finally:
        rate_limiter._hits.clear()


# --- Signed success URLs ---


def test_signed_success_url_roundtrip() -> None:
    key = "signing-key-min-32-chars-xxxxxx"
    url = signed_urls.sign_success_url(
        base_url="http://localhost:3000/dat-ve/thanh-cong/{booking}",
        booking_id=42,
        signing_key=key,
        now=1_700_000_000,
        ttl_seconds=3600,
    )
    assert "42" in url
    assert signed_urls.verify_success_url(url=url, signing_key=key, now=1_700_000_100) == 42


def test_signed_success_url_expired() -> None:
    key = "signing-key-min-32-chars-xxxxxx"
    url = signed_urls.sign_success_url(
        base_url="http://localhost:3000/dat-ve/thanh-cong/{booking}",
        booking_id=7,
        signing_key=key,
        now=1_700_000_000,
        ttl_seconds=10,
    )
    assert signed_urls.verify_success_url(url=url, signing_key=key, now=1_700_000_020) is None


def test_verify_success_token_params() -> None:
    key = "signing-key-min-32-chars-xxxxxx"
    path = "http://localhost:3000/dat-ve/thanh-cong/{booking}"
    url = signed_urls.sign_success_url(
        base_url=path, booking_id=9, signing_key=key, now=1_700_000_000, ttl_seconds=100
    )
    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(url).query)
    assert signed_urls.verify_success_token(
        booking_id=9,
        expires=int(qs["expires"][0]),
        signature=qs["signature"][0],
        path_template=path,
        signing_key=key,
        now=1_700_000_050,
    )


# --- Notes ---


def test_hotel_pickup_notes_and_extract() -> None:
    built = notes.build_hotel_pickup_notes(
        hotel_address="123 Hotel St",
        customer_notes="Call me",
    )
    assert built.startswith(notes.NOTE_HOTEL_PICKUP_PREFIX)
    assert notes.NOTE_CUSTOMER_PREFIX in built
    assert notes.extract_hotel_pickup_address(built) == "123 Hotel St"
    legacy = notes.LEGACY_NOTE_HOTEL_PICKUP_PREFIX + "Old Addr\nmore"
    assert notes.extract_hotel_pickup_address(legacy) == "Old Addr"


def test_sepay_refund_note() -> None:
    line = notes.sepay_refund_note("TXN-1")
    assert line.startswith(notes.NOTE_SEPAY_REFUND_PREFIX)
    assert "TXN-1" in line


def test_pricing_reason_label_format() -> None:
    label = _reason_label("Tet", 40000, 1000)
    assert label == "Tet (global +40,000đ, route +1,000đ)"


# --- Mail failures do not raise ---


@pytest.mark.asyncio
async def test_mail_smtp_failure_logged_not_raised() -> None:
    class Boom:
        async def send(self, *, to, subject, html):
            raise RuntimeError("smtp down")

    set_mail_sender(Boom())  # type: ignore[arg-type]
    try:
        ok = await send_booking_mail(
            kind="confirmation",
            details={
                "booking_id": 1,
                "booking_code": "X",
                "customer_email": "a@b.com",
                "customer_name": "A",
                "route_name": "R",
                "total_price": 1,
            },
            settings=Settings(),
        )
        assert ok is False
    finally:
        set_mail_sender(None)


@pytest.mark.asyncio
async def test_recording_mail_sender() -> None:
    rec = RecordingMailSender()
    set_mail_sender(rec)
    try:
        assert await send_booking_mail(
            kind="approval",
            details={
                "booking_id": 1,
                "booking_code": "X",
                "customer_email": "a@b.com",
                "customer_name": "A",
                "route_name": "R",
                "total_price": 1,
            },
            settings=Settings(admin_notify_email="admin@example.com"),
        )
        assert len(rec.sent) == 1
        assert "a@b.com" in rec.sent[0]["to"]
        assert "admin@example.com" in rec.sent[0]["to"]
    finally:
        set_mail_sender(None)


# --- SePay webhook ---


@pytest.mark.asyncio
async def test_webhook_bad_api_key_401() -> None:
    status, body, mail_id = await sepay_svc.handle_sepay_webhook(
        AsyncMock(), payload=_transfer(), authorization="Apikey wrong", settings=SEPAY
    )
    assert status == 401
    assert body["success"] is False
    assert mail_id is None


@pytest.mark.asyncio
async def test_webhook_rejects_all_when_key_unset() -> None:
    status, _, _ = await sepay_svc.handle_sepay_webhook(
        AsyncMock(), payload=_transfer(), authorization="Apikey ", settings=Settings()
    )
    assert status == 401


@pytest.mark.asyncio
async def test_webhook_money_out_and_other_account_ignored() -> None:
    db = _db_with(_online_booking())
    for payload in (_transfer(transferType="out"), _transfer(accountNumber="999")):
        status, body, mail_id = await sepay_svc.handle_sepay_webhook(
            db, payload=payload, authorization=AUTH, settings=SEPAY
        )
        assert (status, body, mail_id) == (200, {"success": True}, None)
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_underpaid_adds_note_once() -> None:
    booking = _online_booking()
    db = _db_with(booking)
    payload = _transfer(transferAmount=99000)
    for _ in range(2):
        status, _, mail_id = await sepay_svc.handle_sepay_webhook(
            db, payload=payload, authorization=AUTH, settings=SEPAY
        )
        assert status == 200
        assert mail_id is None
    assert booking.payment_status == "unpaid"
    assert booking.notes.count("GD 92704") == 1
    assert notes.NOTE_SEPAY_PAYMENT_PREFIX in booking.notes


@pytest.mark.asyncio
async def test_webhook_pending_booking_noted_not_paid() -> None:
    booking = _online_booking(status="pending")
    status, _, mail_id = await sepay_svc.handle_sepay_webhook(
        _db_with(booking), payload=_transfer(), authorization=AUTH, settings=SEPAY
    )
    assert status == 200
    assert mail_id is None
    assert booking.payment_status == "unpaid"
    assert "GD 92704" in booking.notes


@pytest.mark.asyncio
async def test_webhook_marks_paid_and_idempotent() -> None:
    booking = _online_booking()
    db = _db_with(booking)
    payload = _transfer()
    status, body, mail_id = await sepay_svc.handle_sepay_webhook(
        db, payload=payload, authorization=AUTH, settings=SEPAY
    )
    assert (status, body, mail_id) == (200, {"success": True}, 4)
    assert booking.payment_status == "paid"
    assert booking.payment_transaction_id == "92704"

    status2, _, mail_id2 = await sepay_svc.handle_sepay_webhook(
        db, payload=payload, authorization=AUTH, settings=SEPAY
    )
    assert status2 == 200
    assert mail_id2 is None
    assert booking.notes is None


@pytest.mark.asyncio
async def test_webhook_second_transfer_on_paid_booking_flags_refund() -> None:
    booking = _online_booking(payment_status="paid", payment_transaction_id="1")
    status, _, mail_id = await sepay_svc.handle_sepay_webhook(
        _db_with(booking), payload=_transfer(), authorization=AUTH, settings=SEPAY
    )
    assert status == 200
    assert mail_id is None
    assert "kiểm tra hoàn tiền" in booking.notes


# --- Rate limit ---


def test_rate_limiter_booking_11th_429() -> None:
    limiter = RateLimiter()
    for _ in range(10):
        limiter.hit("test:booking", limit=10)
    with pytest.raises(Exception) as exc:
        limiter.hit("test:booking", limit=10)
    assert exc.value.status_code == 429  # type: ignore[attr-defined]


# --- OpenAPI surface ---


def test_openapi_documents_booking_payment_surface() -> None:
    paths = client.get("/openapi.json").json()["paths"]
    expected = [
        "/api/v1/bookings",
        "/api/v1/bookings/by-code/{code}",
        "/api/v1/bookings/{booking_id}",
        "/api/v1/payments/status/{code}",
        "/api/v1/payments/sepay/checkout/{code}",
        "/api/v1/payments/sepay/webhook",
        "/api/v1/payments/sepay/return/{code}",
        "/api/v1/payments/success-url/verify",
        "/api/v1/admin/bookings/{booking_id}/confirm",
        "/api/v1/admin/bookings/{booking_id}/cancel",
        "/api/v1/admin/bookings/{booking_id}/complete",
    ]
    missing = [p for p in expected if p not in paths]
    assert missing == [], missing
    # C1: public mint endpoint must not exist
    assert "/api/v1/payments/success-url/{booking_id}" not in paths


def test_booking_create_schema_requires_pickup_or_hotel() -> None:
    from pydantic import ValidationError

    from app.presentation.schemas.booking import BookingCreateIn

    base = {
        "trip_id": 1,
        "booking_date": "2026-08-10",
        "quantity": 1,
        "customer_name": "A",
        "customer_phone": "090",
        "customer_email": "a@b.com",
        "dropoff_stop_id": 2,
        "total_price": 100000,
        "payment_method": "cash_on_pickup",
    }
    with pytest.raises(ValidationError):
        BookingCreateIn(**base)
    with pytest.raises(ValidationError):
        BookingCreateIn(**base, is_hotel_pickup=True)
    ok = BookingCreateIn(**base, pickup_stop_id=5)
    assert ok.pickup_stop_id == 5
    hotel = BookingCreateIn(
        **base, is_hotel_pickup=True, hotel_pickup_address="123 St"
    )
    assert hotel.is_hotel_pickup


def test_get_booking_requires_signature_params() -> None:
    r = client.get("/api/v1/bookings/1")
    assert r.status_code == 422  # missing expires + signature


def test_get_booking_rejects_bad_signature() -> None:
    r = client.get(
        "/api/v1/bookings/1",
        params={"expires": 9999999999, "signature": "deadbeef"},
    )
    assert r.status_code == 403



def test_webhook_endpoint_bad_key_via_http() -> None:
    r = client.post(
        "/api/v1/payments/sepay/webhook",
        json=_transfer(),
        headers={"Authorization": "Apikey bad"},
    )
    assert r.status_code == 401
    assert r.json()["success"] is False


# --- Cancel / status unit with mocks ---


@pytest.mark.asyncio
async def test_cancel_paid_online_appends_refund_note() -> None:
    from app.application.booking import booking_cancel as booking_svc

    booking = MagicMock()
    booking.id = 10
    booking.status = "confirmed"
    booking.notes = None
    booking.payment_method = "online_banking"
    booking.payment_status = "paid"
    booking.payment_transaction_id = "TX-99"

    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    db.refresh = AsyncMock()

    out = await booking_svc.cancel_booking(
        db, 10, reason="Customer request", admin_user_id=1
    )
    assert out.email_action == "cancellation"
    assert booking.status == "cancelled"
    assert notes.NOTE_ADMIN_CANCEL_PREFIX in (booking.notes or "")
    assert notes.NOTE_SEPAY_REFUND_PREFIX in (booking.notes or "")


@pytest.mark.asyncio
async def test_cancel_twice_rejected() -> None:
    from app.application.booking import booking_cancel as booking_svc
    from app.application.booking.booking_shared import BookingError

    booking = MagicMock()
    booking.status = "cancelled"
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    with pytest.raises(BookingError):
        await booking_svc.cancel_booking(db, 1)


@pytest.mark.asyncio
async def test_confirm_cash_sets_approval_mail() -> None:
    from app.application.booking import booking_status as booking_svc

    booking = MagicMock()
    booking.status = "pending"
    booking.payment_method = "cash_on_pickup"
    booking.confirmed_at = None
    booking.notes = None
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    db.refresh = AsyncMock()

    out = await booking_svc.update_booking_status(db, 1, "confirmed")
    assert out.email_action == "approval"
    assert booking.confirmed_at is not None


@pytest.mark.asyncio
async def test_confirm_online_sets_payment_request_mail() -> None:
    from app.application.booking import booking_status as booking_svc

    booking = MagicMock()
    booking.status = "pending"
    booking.payment_method = "online_banking"
    booking.confirmed_at = None
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    db.refresh = AsyncMock()

    out = await booking_svc.update_booking_status(db, 1, "confirmed")
    assert out.email_action == "payment_request"


@pytest.mark.asyncio
async def test_reconfirm_sends_no_mail() -> None:
    from datetime import datetime

    from app.application.booking import booking_status as booking_svc

    prior = datetime(2026, 1, 1)
    booking = MagicMock()
    booking.status = "confirmed"
    booking.payment_method = "online_banking"
    booking.confirmed_at = prior
    result = MagicMock()
    result.scalar_one_or_none.return_value = booking
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    db.refresh = AsyncMock()

    out = await booking_svc.update_booking_status(db, 1, "confirmed")
    assert out.email_action is None
    assert booking.confirmed_at == prior
