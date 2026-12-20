"""Phase 2 dashboard parity: admin_list_bookings(upcoming=True) query shape.

Upcoming admin bookings — pending/confirmed
bookings from today onward, ordered by departure, limit 10. No live DB is
stood up here (this repo's DB-backed tests run against real MySQL via
scripts/dev/mysql_smoke_*), so the statement built by list_bookings_admin is
inspected directly via a mocked AsyncSession.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.application.booking import booking_admin_query as booking_svc
from app.main import app

client = TestClient(app)


@pytest.mark.asyncio
async def test_upcoming_filters_to_pending_confirmed_and_orders_by_departure() -> None:
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=0)
    scalars_result = MagicMock()
    scalars_result.all.return_value = []
    execute_result = MagicMock()
    execute_result.scalars.return_value = scalars_result
    db.execute = AsyncMock(return_value=execute_result)

    await booking_svc.list_bookings_admin(db, upcoming=True)

    count_query = str(db.scalar.call_args.args[0])
    assert "trips" in count_query  # joined for departure-time ordering
    assert "bookings.status IN" in count_query
    assert "bookings.booking_date >=" in count_query

    page_query = str(db.execute.call_args.args[0])
    assert "ORDER BY bookings.booking_date" in page_query
    assert "trips.start_time" in page_query


@pytest.mark.asyncio
async def test_non_upcoming_keeps_existing_status_and_search_filters() -> None:
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=0)
    scalars_result = MagicMock()
    scalars_result.all.return_value = []
    execute_result = MagicMock()
    execute_result.scalars.return_value = scalars_result
    db.execute = AsyncMock(return_value=execute_result)

    await booking_svc.list_bookings_admin(db, status_filter="confirmed", q="A01")

    compiled = str(db.scalar.call_args.args[0])
    assert "bookings.status =" in compiled
    assert "bookings.booking_code LIKE" in compiled
    assert "routes.name LIKE" in compiled  # search also matches the route name
    # No departure join outside upcoming mode (route search is an IN subquery).
    assert "JOIN trips ON bookings.trip_id" not in compiled

    page_query = str(db.execute.call_args.args[0])
    assert "ORDER BY bookings.created_at" in page_query


def test_admin_bookings_openapi_documents_upcoming_param() -> None:
    paths = client.get("/openapi.json").json()["paths"]
    params = paths["/api/v1/admin/bookings"]["get"]["parameters"]
    names = {p["name"] for p in params}
    assert "upcoming" in names


@pytest.mark.asyncio
async def test_route_and_departure_date_filters() -> None:
    from datetime import date

    db = AsyncMock()
    db.scalar = AsyncMock(return_value=0)
    scalars_result = MagicMock()
    scalars_result.all.return_value = []
    execute_result = MagicMock()
    execute_result.scalars.return_value = scalars_result
    db.execute = AsyncMock(return_value=execute_result)

    await booking_svc.list_bookings_admin(
        db, route_id=5, date_from=date(2026, 12, 21), date_to=date(2026, 12, 22)
    )

    compiled = str(db.scalar.call_args.args[0])
    assert "trips.route_id =" in compiled
    assert "bookings.booking_date >=" in compiled
    assert "bookings.booking_date <=" in compiled
    page_query = str(db.execute.call_args.args[0])
    # Date-filtered lists read like a manifest: ordered by departure.
    assert "ORDER BY bookings.booking_date ASC, trips.start_time ASC" in page_query


@pytest.mark.asyncio
async def test_counts_respect_route_and_date_filters() -> None:
    from datetime import date

    db = AsyncMock()
    result = MagicMock()
    result.all.return_value = [("pending", 2), ("confirmed", 1)]
    db.execute = AsyncMock(return_value=result)

    counts = await booking_svc.count_bookings_by_status(
        db, route_id=5, date_from=date(2026, 12, 21)
    )

    compiled = str(db.execute.call_args.args[0])
    assert "trips.route_id =" in compiled
    assert "bookings.booking_date >=" in compiled
    assert counts["all"] == 3 and counts["pending"] == 2
