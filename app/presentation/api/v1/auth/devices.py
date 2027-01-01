"""Devices signed in to the admin, and the token sign-in of the Android app."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.application.auth import admin_devices
from app.core.deps import AppSettings, DbSession, session_token
from app.core.rate_limit import client_ip, rate_limiter
from app.core.security import check_login_password
from app.infrastructure.persistence.models import User
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.auth import (
    AdminLoginRequest,
    DeviceLoginOut,
    DeviceLoginRequest,
    DeviceOut,
    LocationIn,
    MessageOut,
    UserOut,
)

router = APIRouter(prefix="/admin/auth/devices", tags=["admin-auth"])

# Shown as is by app versions that do not know about the location rule.
LOCATION_REQUIRED = (
    "Phải cho phép lấy vị trí mới đăng nhập được. Nếu đang dùng app, hãy cập nhật bản mới."
)


def _position(location: LocationIn) -> admin_devices.Position:
    accuracy = location.accuracy
    return admin_devices.Position(
        location.latitude,
        location.longitude,
        None if accuracy is None else round(accuracy),
    )


async def check_admin_login(
    body: AdminLoginRequest, request: Request, db: DbSession
) -> tuple[User, admin_devices.Position]:
    """Shared by the web and the app, so the two cannot be combined to guess more."""
    ip = client_ip(request)
    rate_limiter.hit(f"admin:login:ip:{ip}", limit=20)
    rate_limiter.hit(f"admin:login:combo:{ip}|{body.email.lower()}", limit=5)
    # 400, not 422: older app versions show their own text for a 422.
    if body.location is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=LOCATION_REQUIRED)

    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if not check_login_password(body.password, user.password if user else None):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return user, _position(body.location)


@router.post("/login", response_model=DeviceLoginOut)
async def device_login(
    body: DeviceLoginRequest, request: Request, db: DbSession
) -> DeviceLoginOut:
    user, position = await check_admin_login(body, request, db)
    out = UserOut.model_validate(user)
    token = await admin_devices.issue(
        db,
        user_id=user.id,
        name=body.device_name,
        kind="app",
        position=position,
        ip=client_ip(request),
    )
    return DeviceLoginOut(token=token, user=out)


@router.get("", response_model=list[DeviceOut])
async def list_devices(
    request: Request, db: DbSession, settings: AppSettings, admin: AdminUser
) -> list[DeviceOut]:
    token = session_token(request, settings)
    current = await admin_devices.find(db, token) if token else None
    return [
        DeviceOut.model_validate(d).model_copy(
            update={"is_current": current is not None and d.id == current.id}
        )
        for d in await admin_devices.list_for_user(db, admin.id)
    ]


@router.post("/location", response_model=MessageOut)
async def update_location(
    body: LocationIn,
    request: Request,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> MessageOut:
    token = session_token(request, settings)
    await admin_devices.update_position(
        db, token or "", _position(body), client_ip(request)
    )
    return MessageOut(message="Location updated")


@router.post("/revoke-others", response_model=MessageOut)
async def revoke_other_devices(
    request: Request,
    db: DbSession,
    settings: AppSettings,
    admin: AdminUser,
    _origin: SameOrigin,
) -> MessageOut:
    count = await admin_devices.revoke_others(
        db, user_id=admin.id, token=session_token(request, settings) or ""
    )
    return MessageOut(message=f"{count} devices signed out")


@router.delete("/{device_id}", response_model=MessageOut)
async def revoke_device(
    device_id: int, db: DbSession, admin: AdminUser, _origin: SameOrigin
) -> MessageOut:
    if not await admin_devices.revoke(db, user_id=admin.id, device_id=device_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    return MessageOut(message="Device signed out")


@router.post("/logout", response_model=MessageOut)
async def device_logout(
    request: Request,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> MessageOut:
    token = session_token(request, settings)
    if token:
        await admin_devices.revoke_token(db, token)
    return MessageOut(message="Logged out")
