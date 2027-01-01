"""Auth session: login, register, verify-email, logout, me + admin login."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select

from app.application.auth import admin_devices, customer_accounts, email_verification
from app.core.deps import (
    AppSettings,
    DbSession,
    get_current_user_optional,
    require_same_origin,
)
from app.core.rate_limit import client_ip, rate_limiter
from app.core.security import (
    check_login_password,
    create_access_token,
    hash_password,
)
from app.infrastructure.persistence.models import User
from app.presentation.api.v1.auth.devices import check_admin_login
from app.presentation.schemas.auth import (
    AdminWebLoginRequest,
    LoginRequest,
    MessageOut,
    RegisterPendingOut,
    RegisterRequest,
    ResendVerificationRequest,
    UserOut,
    VerifyEmailRequest,
)

router = APIRouter(prefix="/auth", tags=["auth"])
admin_router = APIRouter(prefix="/admin/auth", tags=["admin-auth"])


def _set_session_cookie(
    response: Response, token: str, settings: AppSettings, *, max_age: int | None
) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,  # type: ignore[arg-type]
        max_age=max_age,
        path="/",
    )


def _clear_session_cookie(response: Response, settings: AppSettings) -> None:
    # Must mirror set_cookie attrs (secure/samesite/httponly/path) or browsers
    # keep the session cookie — especially with SameSite=None; Secure.
    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite=settings.cookie_samesite,  # type: ignore[arg-type]
    )


@router.post("/login", response_model=UserOut, dependencies=[Depends(require_same_origin)])
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
    settings: AppSettings,
) -> User:
    rate_limiter.hit(f"auth:login:ip:{client_ip(request)}", limit=5)

    result = await db.execute(select(User).where(User.email == body.email.lower()))
    user = result.scalar_one_or_none()
    if not check_login_password(body.password, user.password if user else None):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )
    if not email_verification.is_email_verified(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email not verified",
        )
    if user.role == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Use the admin login",
        )
    token = create_access_token(user.id, user.role)
    _set_session_cookie(
        response, token, settings, max_age=settings.jwt_expire_minutes * 60
    )
    return user


@admin_router.post(
    "/login",
    response_model=UserOut,
    dependencies=[Depends(require_same_origin)],
)
async def admin_login(
    body: AdminWebLoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
    settings: AppSettings,
) -> UserOut:
    user, position = await check_admin_login(body, request, db)
    out = UserOut.model_validate(user)
    lifetime = admin_devices.REMEMBER if body.remember else admin_devices.SHORT
    # Signing in again on the same browser replaces its entry in the device list.
    previous = request.cookies.get(settings.cookie_name)
    if previous:
        await admin_devices.revoke_token(db, previous)
    token = await admin_devices.issue(
        db,
        user_id=user.id,
        name=admin_devices.browser_name(request.headers.get("user-agent", "")),
        kind="web",
        position=position,
        ip=client_ip(request),
        lifetime=lifetime,
    )
    # Without "remember me" the cookie also ends with the browser session.
    max_age = int(lifetime.total_seconds()) if body.remember else None
    _set_session_cookie(response, token, settings, max_age=max_age)
    return out


@router.post(
    "/register",
    response_model=RegisterPendingOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_same_origin)],
)
async def register(
    body: RegisterRequest,
    request: Request,
    db: DbSession,
    settings: AppSettings,
) -> RegisterPendingOut:
    rate_limiter.hit(f"auth:register:ip:{client_ip(request)}", limit=5)

    email = customer_accounts.normalize_email(str(body.email))
    # Each register re-issues a code; cap per email so codes cannot be
    # cycled to dodge the per-email verify limit.
    rate_limiter.hit(f"auth:register:email:{email}", limit=5, window_seconds=3600)
    existing = await customer_accounts.get_user_by_email(db, email)

    if existing is not None and existing.password is not None:
        if email_verification.is_email_verified(existing):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Email already registered",
            )
        # Unverified account re-registering: only resend the code. The stored
        # password/profile are kept — overwriting them without proof of email
        # ownership would let anyone set the password of someone's pending
        # account before its owner verifies. A forgotten password can be
        # changed via password reset after verifying.
        user = existing
    elif existing is not None and existing.password is None:
        user = await customer_accounts.claim_guest_user(
            db,
            existing,
            name=body.name,
            password=body.password,
            phone=body.phone,
        )
        user.email_verified_at = None
    else:
        user = User(
            name=body.name.strip(),
            email=email,
            phone=body.phone.strip() if body.phone and body.phone.strip() else None,
            password=hash_password(body.password),
            role="customer",
            email_verified_at=None,
        )
        db.add(user)
        await db.flush()

    await customer_accounts.attach_orphan_bookings(
        db, user_id=user.id, email=email
    )
    await email_verification.issue_verification_code(
        db,
        email=email,
        settings=settings,
        name=user.name,
    )
    await db.commit()

    return RegisterPendingOut(
        email=email,
        verification_required=True,
        message="Verification code sent",
    )


@router.post(
    "/verify-email",
    response_model=UserOut,
    dependencies=[Depends(require_same_origin)],
)
async def verify_email(
    body: VerifyEmailRequest,
    request: Request,
    response: Response,
    db: DbSession,
    settings: AppSettings,
) -> User:
    rate_limiter.hit(f"auth:verify:ip:{client_ip(request)}", limit=10)

    email = customer_accounts.normalize_email(str(body.email))
    # Per-email cap (independent of IP) so the OTP cannot be brute-forced
    # from many addresses.
    attempts_key = f"auth:verify:email:{email}"
    rate_limiter.hit(
        attempts_key,
        limit=email_verification.MAX_VERIFY_ATTEMPTS,
        window_seconds=email_verification.CODE_TTL_MINUTES * 60,
    )
    user = await customer_accounts.get_user_by_email(db, email)
    if user is None or user.password is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code",
        )

    ok = await email_verification.verify_code(db, email=email, code=body.code)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code",
        )

    await email_verification.consume_verification(db, user=user, email=email)
    await db.commit()
    rate_limiter.reset(attempts_key)
    await db.refresh(user)

    token = create_access_token(user.id, user.role)
    _set_session_cookie(
        response, token, settings, max_age=settings.jwt_expire_minutes * 60
    )
    return user


@router.post(
    "/resend-verification",
    response_model=MessageOut,
    dependencies=[Depends(require_same_origin)],
)
async def resend_verification(
    body: ResendVerificationRequest,
    request: Request,
    db: DbSession,
    settings: AppSettings,
) -> MessageOut:
    rate_limiter.hit(f"auth:resend-verify:ip:{client_ip(request)}", limit=5)

    email = customer_accounts.normalize_email(str(body.email))
    rate_limiter.hit(f"auth:resend-verify:email:{email}", limit=5, window_seconds=3600)
    user = await customer_accounts.get_user_by_email(db, email)
    # Always succeed to avoid account enumeration.
    if (
        user is not None
        and user.password is not None
        and not email_verification.is_email_verified(user)
    ):
        await email_verification.issue_verification_code(
            db,
            email=email,
            settings=settings,
            name=user.name,
        )
        await db.commit()
    return MessageOut(message="If that email needs verification, a code was sent")


@router.post("/logout", response_model=MessageOut, dependencies=[Depends(require_same_origin)])
async def logout(
    request: Request, response: Response, db: DbSession, settings: AppSettings
) -> MessageOut:
    token = request.cookies.get(settings.cookie_name)
    if token:
        await admin_devices.revoke_token(db, token)
    _clear_session_cookie(response, settings)
    return MessageOut(message="Logged out")


@router.get("/me", response_model=UserOut | None)
async def me(
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> User | None:
    """Guest-safe session probe: 200 + null when no cookie / invalid session."""
    return user
