"""Customer contact validation: deliverable email + WhatsApp-style phone.

Email: syntax plus a DNS check that the domain really accepts mail (MX/A
record present, not a "null MX" like example.com, domain exists). This is
the strongest check possible without sending a message: whether the mailbox
itself exists can only be proven by delivering to it.

Phone: parsed with libphonenumber and accepted only when it is a valid
number for its country, normalised to E.164 ("+84912345678") — the format
WhatsApp uses (wa.me/<digits>).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import phonenumbers
from email_validator import (
    EmailNotValidError,
    EmailUndeliverableError,
    validate_email,
)

# DNS answers cached per domain: {domain: (ok, expires_at)}
_DOMAIN_CACHE: dict[str, tuple[bool, float]] = {}
_CACHE_TTL_OK = 6 * 3600
_CACHE_TTL_BAD = 10 * 60
_DNS_TIMEOUT = 5
DEFAULT_PHONE_REGION = "VN"


@dataclass
class ContactError(Exception):
    code: str
    field: str
    message: str

    def as_detail(self) -> dict[str, str]:
        return {"error": self.code, "field": self.field, "message": self.message}


def _check_email_sync(email: str, check_deliverability: bool) -> str:
    try:
        syntax = validate_email(email, check_deliverability=False)
    except EmailNotValidError as exc:
        raise ContactError("email_invalid", "customer_email", str(exc)) from exc
    normalized = syntax.normalized
    if not check_deliverability:
        return normalized

    domain = syntax.ascii_domain
    cached = _DOMAIN_CACHE.get(domain)
    now = time.monotonic()
    if cached and cached[1] > now:
        if not cached[0]:
            raise ContactError(
                "email_undeliverable",
                "customer_email",
                f"The domain {domain} does not accept email.",
            )
        return normalized

    try:
        validate_email(
            email,
            check_deliverability=True,
            timeout=_DNS_TIMEOUT,
        )
    except EmailUndeliverableError as exc:
        _DOMAIN_CACHE[domain] = (False, now + _CACHE_TTL_BAD)
        raise ContactError("email_undeliverable", "customer_email", str(exc)) from exc
    except EmailNotValidError as exc:
        raise ContactError("email_invalid", "customer_email", str(exc)) from exc
    # A DNS timeout is reported by email_validator as "unknown" and passes;
    # we fail open so a flaky resolver never blocks real customers.
    _DOMAIN_CACHE[domain] = (True, now + _CACHE_TTL_OK)
    return normalized


async def check_email(email: str, *, check_deliverability: bool = True) -> str:
    """Return the normalised email or raise ContactError."""
    return await asyncio.to_thread(_check_email_sync, email.strip(), check_deliverability)


def normalize_whatsapp_phone(phone: str) -> str:
    """Return E.164 phone or raise ContactError."""
    raw = phone.strip()
    if raw.startswith("00"):
        raw = f"+{raw[2:]}"
    try:
        if raw.startswith("+"):
            parsed = phonenumbers.parse(raw, None)
        elif raw.startswith("0"):
            # National format without country code → Vietnam (e.g. 0912345678).
            parsed = phonenumbers.parse(raw, DEFAULT_PHONE_REGION)
        else:
            parsed = phonenumbers.parse(f"+{raw}", None)
    except phonenumbers.NumberParseException as exc:
        raise ContactError("phone_invalid", "customer_phone", "Invalid phone number.") from exc
    if not phonenumbers.is_valid_number(parsed):
        raise ContactError("phone_invalid", "customer_phone", "Invalid phone number.")
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


async def validate_booking_contact(
    *,
    email: str | None,
    phone: str | None,
    require_email: bool,
    check_deliverability: bool = True,
) -> tuple[str | None, str | None]:
    """Validate the customer's contact channels.

    At least one of email / phone must be usable. When ``require_email`` is
    set (online bank transfer: QR + confirmation go by mail) the email is
    mandatory and must be deliverable. Every channel given must be valid.
    """
    email = (email or "").strip() or None
    phone = (phone or "").strip() or None

    if require_email and not email:
        raise ContactError(
            "email_required_for_online",
            "customer_email",
            "A deliverable email is required for online bank transfer.",
        )
    if not email and not phone:
        raise ContactError(
            "contact_required",
            "customer_email",
            "Provide a valid email or WhatsApp phone number.",
        )

    phone_out = normalize_whatsapp_phone(phone) if phone else None
    email_out = (
        await check_email(email, check_deliverability=check_deliverability)
        if email
        else None
    )
    return email_out, phone_out
