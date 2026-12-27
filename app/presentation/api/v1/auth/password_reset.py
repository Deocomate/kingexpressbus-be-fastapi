"""Auth: forgot-password / reset-password."""

from __future__ import annotations

import html
import logging
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select

from app.application.auth import admin_devices
from app.core.config import Settings
from app.core.deps import AppSettings, DbSession, require_same_origin
from app.core.rate_limit import client_ip, rate_limiter
from app.core.security import hash_password, verify_password
from app.infrastructure.mail.mail_sender import get_mail_sender
from app.infrastructure.persistence.models import PasswordResetToken, User
from app.presentation.schemas.auth import (
    ForgotPasswordRequest,
    MessageOut,
    ResetPasswordRequest,
)

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)

RESET_TTL_MINUTES = 60
RESET_PATH = "/vi/dat-lai-mat-khau"


async def _send_reset_email(settings: Settings, *, user: User, raw_token: str) -> None:
    base = settings.frontend_base_url.rstrip("/")
    link = f"{base}{RESET_PATH}/{quote(raw_token, safe='')}?email={quote(user.email or '', safe='')}"
    safe_link = html.escape(link, quote=True)
    display_name = html.escape((user.name or "").strip() or (user.email or ""))
    body = (
        f"<p>Xin chào {display_name},</p>"
        "<p>Bạn vừa yêu cầu đặt lại mật khẩu tài khoản King Express Bus.</p>"
        f'<p><a href="{safe_link}">Đặt lại mật khẩu</a></p>'
        f"<p>Liên kết có hiệu lực trong {RESET_TTL_MINUTES} phút.</p>"
        "<p>Nếu bạn không yêu cầu, hãy bỏ qua email này.</p>"
    )
    try:
        await get_mail_sender(settings).send(
            to=[user.email],
            subject="Đặt lại mật khẩu King Express Bus",
            html=body,
        )
    except Exception:
        logger.exception("Failed to send password reset email to %s", user.email)


@router.post(
    "/forgot-password",
    response_model=MessageOut,
    dependencies=[Depends(require_same_origin)],
)
async def forgot_password(
    body: ForgotPasswordRequest,
    request: Request,
    db: DbSession,
    settings: AppSettings,
) -> MessageOut:
    rate_limiter.hit(f"auth:forgot:ip:{client_ip(request)}", limit=5)
    email = body.email.lower()
    rate_limiter.hit(f"auth:forgot:email:{email}", limit=3, window_seconds=3600)
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    # Always return success to avoid account enumeration
    # Guest rows (no password) cannot log in; they register instead.
    if user is not None and user.password is not None:
        raw = secrets.token_urlsafe(32)
        token_hash = hash_password(raw)
        existing = await db.get(PasswordResetToken, email)
        if existing:
            existing.token = token_hash
            existing.created_at = datetime.now(UTC).replace(tzinfo=None)
        else:
            db.add(
                PasswordResetToken(
                    email=email,
                    token=token_hash,
                    created_at=datetime.now(UTC).replace(tzinfo=None),
                )
            )
        await db.commit()
        await _send_reset_email(settings, user=user, raw_token=raw)
    return MessageOut(message="If that email exists, a reset link was sent")


@router.post(
    "/reset-password",
    response_model=MessageOut,
    dependencies=[Depends(require_same_origin)],
)
async def reset_password(
    body: ResetPasswordRequest,
    request: Request,
    db: DbSession,
) -> MessageOut:
    rate_limiter.hit(f"auth:reset:ip:{client_ip(request)}", limit=5)
    email = body.email.lower()
    rate_limiter.hit(f"auth:reset:email:{email}", limit=5, window_seconds=3600)
    row = await db.get(PasswordResetToken, email)
    if row is None or not verify_password(body.token, row.token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token",
        )
    if row.created_at is None or row.created_at < datetime.now(UTC).replace(
        tzinfo=None
    ) - timedelta(minutes=RESET_TTL_MINUTES):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token",
        )

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token",
        )

    user.password = hash_password(body.password)
    # The token arrived by email, so the address is proven.
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(UTC).replace(tzinfo=None)
    await db.delete(row)
    await admin_devices.revoke_all(db, user.id)
    await db.commit()
    return MessageOut(message="Password updated")
