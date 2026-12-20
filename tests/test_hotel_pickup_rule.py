"""Hotel pickup is only offered on routes departing from Hà Nội."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.application.catalog import hotel_pickup

HANOI_ID = 1


def _db():
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=HANOI_ID)
    return db


@pytest.mark.asyncio
async def test_allowed_when_departing_hanoi() -> None:
    assert await hotel_pickup.allowed_for(_db(), HANOI_ID, True) is True


@pytest.mark.asyncio
async def test_refused_when_departing_elsewhere() -> None:
    # e.g. Sapa → Hà Nội: pickup is in Sapa, no hotel pickup.
    assert await hotel_pickup.allowed_for(_db(), 2, True) is False


@pytest.mark.asyncio
async def test_off_stays_off() -> None:
    assert await hotel_pickup.allowed_for(_db(), HANOI_ID, False) is False
