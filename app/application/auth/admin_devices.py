"""Admin sign-ins: one revocable token per browser, phone or computer."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import AdminDevice, User

# A device that has not been used for this long has to sign in again.
IDLE_DAYS = 60
# Web sign-in with and without "remember me".
REMEMBER = timedelta(days=30)
SHORT = timedelta(hours=24)
# last_used_at is only written this often, not on every request.
_TOUCH_EVERY = timedelta(hours=1)

_BROWSERS = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser", "Samsung Internet"),
    ("coc_coc", "Cốc Cốc"),
    ("FxiOS", "Firefox"),
    ("Firefox", "Firefox"),
    ("CriOS", "Chrome"),
    ("Chrome", "Chrome"),
    ("Safari", "Safari"),
)
_SYSTEMS = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("Mac OS X", "Mac"),
    ("CrOS", "ChromeOS"),
    ("Linux", "Linux"),
)


@dataclass(frozen=True)
class Position:
    latitude: float
    longitude: float
    accuracy_m: int | None = None


def browser_name(user_agent: str) -> str:
    """'Chrome trên Windows' from a User-Agent header."""

    def first(table: tuple[tuple[str, str], ...]) -> str | None:
        return next((name for mark, name in table if re.search(mark, user_agent)), None)

    return f"{first(_BROWSERS) or 'Trình duyệt'} trên {first(_SYSTEMS) or 'thiết bị lạ'}"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _hash(token: str) -> str:
    # The token is 256 random bits, so a fast hash is enough.
    return hashlib.sha256(token.encode()).hexdigest()


def _active() -> tuple:
    now = _now()
    return (
        AdminDevice.last_used_at >= now - timedelta(days=IDLE_DAYS),
        or_(AdminDevice.expires_at.is_(None), AdminDevice.expires_at > now),
    )


def _place(device: AdminDevice, position: Position, ip: str) -> None:
    device.latitude = position.latitude
    device.longitude = position.longitude
    device.accuracy_m = position.accuracy_m
    device.located_at = _now()
    device.ip = ip[:45]


async def issue(
    db: AsyncSession,
    *,
    user_id: int,
    name: str,
    kind: str,
    position: Position,
    ip: str,
    lifetime: timedelta | None = None,
) -> str:
    """Register a device and return its token (shown only this once)."""
    token = secrets.token_urlsafe(32)
    now = _now()
    await db.execute(
        delete(AdminDevice).where(
            AdminDevice.user_id == user_id, AdminDevice.expires_at <= now
        )
    )
    device = AdminDevice(
        user_id=user_id,
        name=name,
        kind=kind,
        token_hash=_hash(token),
        created_at=now,
        last_used_at=now,
        expires_at=now + lifetime if lifetime else None,
    )
    _place(device, position, ip)
    db.add(device)
    await db.commit()
    return token


async def find(db: AsyncSession, token: str) -> AdminDevice | None:
    return await db.scalar(
        select(AdminDevice).where(AdminDevice.token_hash == _hash(token), *_active())
    )


async def authenticate(db: AsyncSession, token: str) -> User | None:
    device = await find(db, token)
    if device is None:
        return None
    if device.last_used_at < _now() - _TOUCH_EVERY:
        device.last_used_at = _now()
        await db.commit()
    return await db.get(User, device.user_id)


async def update_position(
    db: AsyncSession, token: str, position: Position, ip: str
) -> None:
    device = await find(db, token)
    if device is not None:
        _place(device, position, ip)
        device.last_used_at = _now()
        await db.commit()


async def list_for_user(db: AsyncSession, user_id: int) -> list[AdminDevice]:
    rows = await db.scalars(
        select(AdminDevice)
        .where(AdminDevice.user_id == user_id, *_active())
        .order_by(AdminDevice.last_used_at.desc(), AdminDevice.id.desc())
    )
    return list(rows)


async def revoke(db: AsyncSession, *, user_id: int, device_id: int) -> bool:
    result = await db.execute(
        delete(AdminDevice).where(
            AdminDevice.id == device_id, AdminDevice.user_id == user_id
        )
    )
    await db.commit()
    return result.rowcount > 0


async def revoke_token(db: AsyncSession, token: str) -> None:
    await db.execute(delete(AdminDevice).where(AdminDevice.token_hash == _hash(token)))
    await db.commit()


async def revoke_others(db: AsyncSession, *, user_id: int, token: str) -> int:
    """Sign out every device except the one holding `token`."""
    result = await db.execute(
        delete(AdminDevice).where(
            AdminDevice.user_id == user_id, AdminDevice.token_hash != _hash(token)
        )
    )
    await db.commit()
    return result.rowcount


async def revoke_all(db: AsyncSession, user_id: int) -> None:
    """Sign every device out. The caller commits."""
    await db.execute(delete(AdminDevice).where(AdminDevice.user_id == user_id))
