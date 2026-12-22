"""Admin "send payment-received email" action: eligibility and dispatch."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.application.booking.booking_payment import paid_mail_blocker
from app.infrastructure.mail.mail_templates import render_booking_mail
from app.main import app
from app.presentation.api.v1.admin.bookings import bookings_actions
from tests.test_mail_templates import _details

URL = "/api/v1/admin/bookings/7/payment-email"


def _booking(**overrides):
    base = dict(
        id=7,
        status="confirmed",
        payment_status="paid",
        customer_email="guest@example.com",
        deleted_at=None,
    )
    return SimpleNamespace(**{**base, **overrides})


@pytest.mark.parametrize(
    "overrides",
    [
        {"payment_status": "unpaid"},
        {"customer_email": None},
        {"status": "pending"},
        {"status": "cancelled"},
        {"status": "completed"},
    ],
)
async def test_ineligible_booking_sends_nothing(admin_client, monkeypatch, overrides) -> None:
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(bookings_actions.mail_svc, "queue_booking_mail", send)
    booking = _booking(**overrides)
    monkeypatch.setattr(
        bookings_actions.booking_query, "get_booking_by_id", AsyncMock(return_value=booking)
    )
    assert paid_mail_blocker(booking)
    assert (await admin_client.post(URL)).status_code == 422
    send.assert_not_awaited()


@pytest.mark.parametrize("queued, status_code", [(True, 200), (False, 502)])
async def test_sends_payment_success_mail(
    admin_client, monkeypatch, queued, status_code
) -> None:
    send = AsyncMock(return_value=queued)
    monkeypatch.setattr(bookings_actions.mail_svc, "queue_booking_mail", send)
    monkeypatch.setattr(
        bookings_actions.booking_query,
        "get_booking_by_id",
        AsyncMock(return_value=_booking()),
    )
    assert (await admin_client.post(URL)).status_code == status_code
    assert send.await_args.kwargs["kind"] == "payment_success"
    assert send.await_args.kwargs["booking_id"] == 7


def test_requires_admin() -> None:
    assert TestClient(app).post(URL).status_code in (401, 403)


def test_mail_shows_collected_amount_when_it_differs() -> None:
    _, html = render_booking_mail(
        "payment_success",
        _details(payment_status="paid", paid_amount_display="1,110,000đ"),
    )
    assert "Số tiền đã thu" in html
    assert "1,110,000đ" in html
    _, html = render_booking_mail("payment_success", _details(payment_status="paid"))
    assert "Số tiền đã thu" not in html
