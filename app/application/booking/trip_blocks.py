"""Which block, if any, closes a trip on a date.

A block with no trip (`trip_id` NULL) closes every trip on its dates, for big
holidays when nothing is left. Every read of blocks goes through here, so no
caller can forget those.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import TripBlock


def _blocks_on(entity, trip_ids: list[int], travel_date: date) -> Select:
    """A trip's own block comes before one that covers all trips."""
    return (
        select(entity)
        .where(
            or_(TripBlock.trip_id.in_(trip_ids), TripBlock.trip_id.is_(None)),
            TripBlock.start_date <= travel_date,
            TripBlock.end_date >= travel_date,
        )
        .order_by(TripBlock.trip_id.is_(None), TripBlock.id)
    )


async def block_type_on(
    db: AsyncSession, trip_id: int, travel_date: date
) -> str | None:
    return await db.scalar(
        _blocks_on(TripBlock.block_type, [trip_id], travel_date).limit(1)
    )


async def block_map(
    db: AsyncSession, trip_ids: list[int], travel_date: date
) -> dict[int, TripBlock]:
    """Block per trip id; trips that run are absent."""
    if not trip_ids:
        return {}
    out: dict[int, TripBlock] = {}
    for block in await db.scalars(_blocks_on(TripBlock, trip_ids, travel_date)):
        for trip_id in trip_ids if block.trip_id is None else [block.trip_id]:
            out.setdefault(trip_id, block)
    return out
