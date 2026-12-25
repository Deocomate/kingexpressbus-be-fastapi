"""Checks a drafted answer against the facts before it reaches a customer.

The prompt asks the model to stay with the data; this makes sure of the parts
that cost money or trust: prices, times, booking codes, payment claims.
"""

from __future__ import annotations

import re

from app.application.whatsapp.tools import ToolState

_CURRENCY = r"(?:vnd|vnđ|đồng|dong|₫|đ)(?![a-zà-ỹ])"
# 290,000 | 290.000 | 290 000 | 290000 | 1.5 (million)
_NUMBER = (
    r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3})+|\d{1,3}(?:[ \u00a0]\d{3})+"
    r"|\d+(?:[.,]\d+)?)"
)
_MONEY = re.compile(rf"{_NUMBER}\s*(k|nghìn|ngàn|triệu|million)?\s*{_CURRENCY}", re.I)
_MONEY_PREFIX = re.compile(r"(?:vnd|₫)\s*(\d[\d.,]*)", re.I)
_MONEY_K = re.compile(r"\b(\d{2,5})\s?k\b", re.I)
_FOREIGN = re.compile(r"(?:[$€£]\s?\d|\d\s?(?:[$€£]|usd|eur|gbp|dollars?|euros?)\b)", re.I)
_TIME = re.compile(r"\b(\d{1,2})(?::|h\s?)(\d{2})(?!\d)(?:\s*([ap])\.?m\b)?", re.I)
_CODE = re.compile(r"\bWEB\d{8}\b", re.I)
_PLACEHOLDER = re.compile(r"\[[A-Z][^\]\n]{1,40}\](?!\()")
_PAID_CLAIM = re.compile(
    r"\b(?:have|we've|has been|was|is) (?:successfully |now )?received (?:your |the )?payment"
    r"|\breceived your (?:payment|transfer|money)"
    r"|\bpayment (?:is|was|has been) (?:successfully )?(?:received|confirmed|verified|completed)"
    r"|đã nhận (?:được )?(?:tiền|thanh toán|khoản|chuyển khoản)"
    r"|đã xác nhận (?:thanh toán|chuyển khoản)|thanh toán (?:đã )?thành công",
    re.I,
)
_CANCEL_CLAIM = re.compile(
    r"\b(?:have|has been|is now|was|is) cancell?ed\b|đã (?:được )?h(?:ủy|uỷ)|đã bị h(?:ủy|uỷ)", re.I
)
_REFUND_CLAIM = re.compile(
    r"\bwe(?:'ll| will| have|'ve) refund|\brefund (?:has been|is|was|will be) "
    r"(?:issued|processed|approved|sent)|\byou will (?:get|receive) (?:a |your )?(?:full )?refund"
    r"|(?:đã|sẽ) (?:được )?hoàn (?:tiền|lại)",
    re.I,
)
# "once your payment is confirmed" promises nothing.
_CONDITIONAL = re.compile(
    r"\b(?:once|after|when|until|if|as soon as|before|whether|not|unless)\b|n't\b"
    r"|khi|sau khi|nếu|chưa|trước khi|để|không",
    re.I,
)


def _amount(number: str, unit: str | None) -> int:
    unit = (unit or "").lower()
    if unit in ("triệu", "million"):
        try:
            return round(float(number.replace(",", ".").replace(" ", "")) * 1_000_000)
        except ValueError:
            return -1
    value = int(re.sub(r"\D", "", number) or 0)
    return value * 1000 if unit in ("k", "nghìn", "ngàn") else value


def money_in(text: str) -> set[int]:
    found = {_amount(m[1], m[2]) for m in _MONEY.finditer(text)}
    found |= {_amount(m[1], None) for m in _MONEY_PREFIX.finditer(text)}
    found |= {int(m[1]) * 1000 for m in _MONEY_K.finditer(text)}
    return found


def times_in(text: str) -> set[tuple[int, int]]:
    out = set()
    for m in _TIME.finditer(text):
        hour, minute, half = int(m[1]), int(m[2]), (m[3] or "").lower()
        if half == "p" and hour < 12:
            hour += 12
        elif half == "a" and hour == 12:
            hour = 0
        out.add((hour, minute))
    return out


def _claims(pattern: re.Pattern[str], text: str) -> bool:
    for sentence in re.split(r"(?<=[.!?\n])\s*", text):
        match = pattern.search(sentence)
        if match and not _CONDITIONAL.search(sentence[: match.start()]):
            return True
    return False


def problems(text: str, state: ToolState, *, said_by_us: str, whole_chat: str) -> list[str]:
    """Why this answer must not be sent; empty when it is fine.

    ``said_by_us`` holds earlier bot/staff messages: a price the customer
    claims is not a fact, a price we already gave is.
    """
    found: list[str] = []
    facts = "\n".join(state.facts)
    if not text.strip():
        return ["The answer is empty."]
    if len(text) > 3500:
        found.append("The answer is too long; keep it under 1200 characters.")

    known = {int(n) for n in re.findall(r"(?<![\w.])\d{4,}(?![\w.])", facts)}
    known |= money_in(said_by_us)
    known |= {p * n for p in state.unit_prices for n in range(1, 31)}
    wrong = sorted(money_in(text) - known - {0})
    if wrong:
        found.append(f"These amounts are not in the tool results: {wrong}.")
    if _FOREIGN.search(text):
        found.append("Prices are in VND only; do not convert to other currencies.")

    late = times_in(text) - times_in(facts) - times_in(whole_chat)
    if late:
        listed = ", ".join(f"{h:02d}:{m:02d}" for h, m in sorted(late))
        found.append(f"These times are not in the tool results: {listed}.")

    codes = {c.upper() for c in _CODE.findall(text)}
    if codes - {c.upper() for c in _CODE.findall(facts + whole_chat)}:
        found.append("The answer has a booking code that does not exist.")
    if _PLACEHOLDER.search(text):
        found.append("The answer still has a [placeholder].")

    if not state.has_paid_booking and _claims(_PAID_CLAIM, text):
        found.append("No booking is marked PAID: do not say that a payment was received.")
    if not state.has_cancelled_booking and _claims(_CANCEL_CLAIM, text):
        found.append("You cannot cancel bookings: do not say that one is cancelled.")
    if _claims(_REFUND_CLAIM, text):
        found.append("You cannot refund or promise a refund; hand over to staff.")
    return found
