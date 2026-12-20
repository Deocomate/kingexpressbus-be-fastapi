"""Hotel pickup is offered only where the trip departs from Hà Nội.

Business rule: the office picks guests up at their hotel in Hanoi's Old
Quarter only. A route may have ``available_hotel_pickup`` on only when its
departure province is Hà Nội; admin writes force it off otherwise and
booking creation re-checks it.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import Province

HOTEL_PICKUP_PROVINCE_SLUG = "ha-noi"


async def hotel_pickup_province_id(db: AsyncSession) -> int | None:
    return await db.scalar(
        select(Province.id).where(Province.slug == HOTEL_PICKUP_PROVINCE_SLUG)
    )


async def allowed_for(db: AsyncSession, province_start_id: int | None, wanted: bool) -> bool:
    """`wanted` only if the route departs from Hà Nội."""
    if not wanted or province_start_id is None:
        return False
    return province_start_id == await hotel_pickup_province_id(db)
