"""Sign-in tokens of the admin Android app: one per phone, revocable."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import AdminDevice, User

# A phone that has not opened the app for this long has to sign in again.
IDLE_DAYS = 60
# last_used_at is only written this often, not on every request.
_TOUCH_EVERY = timedelta(hours=1)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _hash(token: str) -> str:
    # The token is 256 random bits, so a fast hash is enough.
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(db: AsyncSession, *, user_id: int, name: str) -> str:
    """Register a phone and return its token (shown only this once)."""
    token = secrets.token_urlsafe(32)
    now = _now()
    db.add(
        AdminDevice(
            user_id=user_id,
            name=name,
            token_hash=_hash(token),
            created_at=now,
            last_used_at=now,
        )
    )
    await db.commit()
    return token


async def find(db: AsyncSession, token: str) -> AdminDevice | None:
    device = await db.scalar(
        select(AdminDevice).where(AdminDevice.token_hash == _hash(token))
    )
    if device is None or device.last_used_at < _now() - timedelta(days=IDLE_DAYS):
        return None
    return device


async def authenticate(db: AsyncSession, token: str) -> User | None:
    device = await find(db, token)
    if device is None:
        return None
    if device.last_used_at < _now() - _TOUCH_EVERY:
        device.last_used_at = _now()
        await db.commit()
    return await db.get(User, device.user_id)


async def list_for_user(db: AsyncSession, user_id: int) -> list[AdminDevice]:
    rows = await db.scalars(
        select(AdminDevice)
        .where(
            AdminDevice.user_id == user_id,
            AdminDevice.last_used_at >= _now() - timedelta(days=IDLE_DAYS),
        )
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


async def revoke_all(db: AsyncSession, user_id: int) -> None:
    """Sign every phone out. The caller commits."""
    await db.execute(delete(AdminDevice).where(AdminDevice.user_id == user_id))
