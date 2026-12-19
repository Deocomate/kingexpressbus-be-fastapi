"""Customer contact rules: deliverable email / WhatsApp phone (no DB, no DNS)."""

from __future__ import annotations

import pytest

from app.core import contact_validation as cv
from app.core.contact_validation import ContactError, validate_booking_contact


async def _run(**kw):
    kw.setdefault("check_deliverability", False)
    return await validate_booking_contact(**kw)


async def test_phone_only_ok_for_cash():
    email, phone = await _run(email=None, phone="+84 912 345 678", require_email=False)
    assert email is None
    assert phone == "+84912345678"


@pytest.mark.parametrize("phone", ["+8412", "12345", "+1 000 000 0000", "abc"])
async def test_invalid_phone_rejected(phone):
    with pytest.raises(ContactError) as exc:
        await _run(email=None, phone=phone, require_email=False)
    assert exc.value.code == "phone_invalid"


async def test_online_payment_requires_email():
    with pytest.raises(ContactError) as exc:
        await _run(email=None, phone="+84912345678", require_email=True)
    assert exc.value.code == "email_required_for_online"


async def test_no_contact_rejected():
    with pytest.raises(ContactError) as exc:
        await _run(email="  ", phone="", require_email=False)
    assert exc.value.code == "contact_required"


async def test_bad_email_syntax_rejected():
    with pytest.raises(ContactError) as exc:
        await _run(email="abc@", phone=None, require_email=False)
    assert exc.value.code == "email_invalid"


async def test_undeliverable_domain_rejected(monkeypatch):
    def fake_validate(email, check_deliverability=False, **_):
        if check_deliverability:
            raise cv.EmailUndeliverableError("The domain does not accept email.")
        return real(email, check_deliverability=False)

    real = cv.validate_email
    monkeypatch.setattr(cv, "validate_email", fake_validate)
    cv._DOMAIN_CACHE.clear()
    with pytest.raises(ContactError) as exc:
        await validate_booking_contact(
            email="guest@nomail-domain.vn",
            phone=None,
            require_email=True,
            check_deliverability=True,
        )
    assert exc.value.code == "email_undeliverable"
    # Cached: second call fails without hitting DNS again.
    monkeypatch.setattr(cv, "validate_email", real)
    with pytest.raises(ContactError):
        await validate_booking_contact(
            email="other@nomail-domain.vn",
            phone=None,
            require_email=True,
            check_deliverability=True,
        )
    cv._DOMAIN_CACHE.clear()


async def test_vn_national_format_normalised():
    _, phone = await _run(email=None, phone="0901234567", require_email=False)
    assert phone == "+84901234567"
