"""Admin Android app sign-in: a bearer token per phone instead of the cookie."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.application.auth import admin_devices
from app.core.deps import DbSession, bearer_token
from app.core.rate_limit import client_ip, rate_limiter
from app.core.security import check_login_password
from app.infrastructure.persistence.models import User
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.auth import (
    DeviceLoginOut,
    DeviceLoginRequest,
    DeviceOut,
    MessageOut,
    UserOut,
)

router = APIRouter(prefix="/admin/auth/devices", tags=["admin-auth"])


@router.post("/login", response_model=DeviceLoginOut)
async def device_login(
    body: DeviceLoginRequest, request: Request, db: DbSession
) -> DeviceLoginOut:
    # Same buckets as the web login, so the two cannot be combined to guess more.
    ip = client_ip(request)
    rate_limiter.hit(f"admin:login:ip:{ip}", limit=20)
    rate_limiter.hit(f"admin:login:combo:{ip}|{body.email.lower()}", limit=5)

    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if not check_login_password(body.password, user.password if user else None):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Admin role required")
    out = UserOut.model_validate(user)
    token = await admin_devices.issue(db, user_id=user.id, name=body.device_name)
    return DeviceLoginOut(token=token, user=out)


@router.get("", response_model=list[DeviceOut])
async def list_devices(
    request: Request, db: DbSession, admin: AdminUser
) -> list[DeviceOut]:
    token = bearer_token(request)
    current = await admin_devices.find(db, token) if token else None
    return [
        DeviceOut(
            id=d.id,
            name=d.name,
            created_at=d.created_at,
            last_used_at=d.last_used_at,
            is_current=current is not None and d.id == current.id,
        )
        for d in await admin_devices.list_for_user(db, admin.id)
    ]


@router.delete("/{device_id}", response_model=MessageOut)
async def revoke_device(
    device_id: int, db: DbSession, admin: AdminUser, _origin: SameOrigin
) -> MessageOut:
    if not await admin_devices.revoke(db, user_id=admin.id, device_id=device_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    return MessageOut(message="Device signed out")


@router.post("/logout", response_model=MessageOut)
async def device_logout(request: Request, db: DbSession, admin: AdminUser) -> MessageOut:
    token = bearer_token(request)
    device = await admin_devices.find(db, token) if token else None
    if device is not None:
        await admin_devices.revoke(db, user_id=admin.id, device_id=device.id)
    return MessageOut(message="Logged out")
