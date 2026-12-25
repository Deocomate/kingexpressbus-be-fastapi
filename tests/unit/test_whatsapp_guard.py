"""WhatsApp bot answer checks: prices, times, payment claims, phone matching."""

from __future__ import annotations

import json

import pytest

from app.application.whatsapp import guard
from app.application.whatsapp.tools import ToolState, phone_variants
from app.infrastructure.whatsapp.client import verify_signature


def _state(**kw) -> ToolState:
    fact = {"departure": "21:30", "price_vnd_per_person": 290000, "duration": "9h 30m"}
    return ToolState(facts=[json.dumps(fact)], unit_prices={290000}, **kw)


def _check(text: str, state: ToolState | None = None, ours: str = "", chat: str = "") -> list[str]:
    return guard.problems(text, state or _state(), said_by_us=ours, whole_chat=chat)


@pytest.mark.parametrize(
    "text",
    [
        "The 21:30 bus costs *290,000 VND* per person.",
        "The 9:30 PM bus costs 290.000đ, two seats are 580.000đ.",
        "Xe 21h30 giá 290k ạ, đi hết khoảng 9h30.",
        "Passengers: 2\n290 000 VND at 21:30 at our office",
        "Your seats are secured once your payment is confirmed.",
        "Your booking is not paid yet, we have not received your payment.",
        "Nhà xe chưa nhận được thanh toán của bạn.",
        "Sau khi đã nhận được tiền, nhân viên sẽ báo lại ạ.",
        "Your booking will be cancelled if it is not paid in time.",
        "Our office is at 19 Hang Thiec, open 24/7.",
    ],
)
def test_grounded_answers_pass(text: str) -> None:
    assert _check(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "The bus costs 250,000 VND.",
        "Giá vé 250k ạ.",
        "Giá 1,5 triệu đồng.",
        "That is about $12 per person.",
        "The bus leaves at 08:15.",
        "The bus leaves at 9:30 AM pickup at 7:00.",
        "Thank you! We have received your payment.",
        "Your payment has been confirmed.",
        "Dạ nhà xe đã nhận được tiền ạ.",
        "Your booking has been cancelled.",
        "Dạ em đã hủy vé cho mình rồi ạ.",
        "We will refund you today.",
        "Hello [Customer name], thank you!",
        "Your code is WEB12345678.",
        "",
    ],
)
def test_invented_answers_are_blocked(text: str) -> None:
    assert _check(text)


def test_payment_claim_needs_a_paid_booking() -> None:
    text = "Thank you! We have received your payment."
    assert _check(text, _state(has_paid_booking=True)) == []


def test_price_claimed_by_customer_is_not_a_fact() -> None:
    text = "Yes, 100,000 VND is fine."
    assert _check(text, chat="Your colleague said 100,000 VND")
    assert _check(text, ours="The price is 100,000 VND") == []


@pytest.mark.parametrize(
    ("wa_id", "stored"),
    [
        ("84912345678", "84912345678"),
        ("84912345678", "0912345678"),
        ("5215512345678", "525512345678"),
        ("551187654321", "5511987654321"),
    ],
)
def test_phone_variants(wa_id: str, stored: str) -> None:
    assert stored in phone_variants(wa_id)


def test_phone_variants_need_a_real_number() -> None:
    assert phone_variants("") == phone_variants("123") == set()


def test_signature() -> None:
    # HMAC-SHA256("secret", "{}")
    good = "sha256=77325902caca812dc259733aacd046b73817372c777b8d95b402647474516e13"
    assert verify_signature(b"{}", good, "secret")
    assert not verify_signature(b"{ }", good, "secret")
    assert not verify_signature(b"{}", good, "")
    assert not verify_signature(b"{}", None, "secret")
