"""6-digit email verification OTP for signup / guest claim."""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.infrastructure.mail.mail_sender import get_mail_sender
from app.infrastructure.mail.mail_templates import render_verification_mail
from app.infrastructure.mail.service_mail import web_profile_bits
from app.infrastructure.persistence.models import EmailVerificationToken, User

logger = logging.getLogger(__name__)

CODE_TTL_MINUTES = 15
CODE_LENGTH = 6
# Failed verify attempts allowed per email within the code TTL (any IP).
MAX_VERIFY_ATTEMPTS = 5


def generate_code() -> str:
    return f"{secrets.randbelow(10**CODE_LENGTH):0{CODE_LENGTH}d}"


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def issue_verification_code(
    db: AsyncSession,
    *,
    email: str,
    settings: Settings,
    name: str | None = None,
) -> str:
    """Store a hashed 6-digit code and send it by email. Returns the plaintext code."""
    email_norm = email.strip().lower()
    code = generate_code()
    token_hash = hash_password(code)
    now = _utcnow_naive()

    existing = await db.get(EmailVerificationToken, email_norm)
    if existing:
        existing.token = token_hash
        existing.created_at = now
    else:
        db.add(
            EmailVerificationToken(
                email=email_norm,
                token=token_hash,
                created_at=now,
            )
        )
    await db.flush()

    display_name = (name or "").strip() or email_norm
    try:
        brand = await web_profile_bits(db, settings)
    except Exception:
        logger.exception("Could not load web profile for verification mail")
        brand = {}
    subject, body = render_verification_mail(
        {
            **brand,
            "display_name": display_name,
            "code": code,
            "ttl_minutes": CODE_TTL_MINUTES,
        }
    )
    try:
        await get_mail_sender(settings).send(
            to=[email_norm],
            subject=subject,
            html=body,
        )
    except Exception:
        logger.exception("Failed to send verification email to %s", email_norm)
        # Still keep the token so resend / tests can proceed; SMTP may be unset locally.
        logger.info("Verification code issued for %s (mail may be skipped)", email_norm)

    return code


async def verify_code(
    db: AsyncSession,
    *,
    email: str,
    code: str,
) -> bool:
    email_norm = email.strip().lower()
    row = await db.get(EmailVerificationToken, email_norm)
    if row is None or not verify_password(code.strip(), row.token):
        return False
    if row.created_at is None or row.created_at < _utcnow_naive() - timedelta(
        minutes=CODE_TTL_MINUTES
    ):
        return False
    return True


async def consume_verification(
    db: AsyncSession,
    *,
    user: User,
    email: str,
) -> None:
    email_norm = email.strip().lower()
    user.email_verified_at = _utcnow_naive()
    row = await db.get(EmailVerificationToken, email_norm)
    if row is not None:
        await db.delete(row)
    await db.flush()


def is_email_verified(user: User) -> bool:
    return user.email_verified_at is not None
