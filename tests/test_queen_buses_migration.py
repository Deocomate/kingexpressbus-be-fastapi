"""Central routes get their own coaches; Sapa keeps the old ones (migration 0024)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_PATH = Path(__file__).resolve().parent.parent / "alembic/versions/0024_queen_buses_central.py"
_spec = importlib.util.spec_from_file_location("migration_0024", _PATH)
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


def _check(connection: sa.Connection) -> None:
    def run(sql: str, **params):
        return connection.execute(sa.text(sql), params)

    def insert(table: str, **values) -> int:
        columns = ", ".join(values)
        binds = ", ".join(f":{name}" for name in values)
        return run(f"INSERT INTO {table} ({columns}) VALUES ({binds})", **values).lastrowid

    def province(slug: str) -> int:
        found = run("SELECT id FROM provinces WHERE slug = :s", s=slug).scalar()
        return found or insert("provinces", name=slug, slug=slug, priority=0)

    old_photo = "/assets/client/images/kingexpressbus/sleeper/1.jpg"
    bus = insert(
        "buses",
        name="Sleeper",
        model_name="Sleeper Bus",
        seat_count=48,
        image_list_url=f'["{old_photo}"]',
        priority=0,
    )
    service = insert("bus_services", name="Water 0024", priority=0)
    insert("bus_bus_service", bus_id=bus, bus_service_id=service)

    def trip(start: str, end: str) -> int:
        route = insert(
            "routes",
            province_start_id=province(start),
            province_end_id=province(end),
            name=f"{start}-{end}",
            slug=f"m24-{start}-{end}",
            priority=0,
            available_hotel_pickup=False,
            price_default=1,
        )
        return insert(
            "trips",
            bus_id=bus,
            route_id=route,
            start_time="08:00:00",
            end_time="20:00:00",
            price=1,
            is_active=True,
            priority=0,
        )

    central = [trip("ha-noi", "phong-nha"), trip("hue", "ha-noi")]
    others = [trip("sapa", "hue"), trip("ha-noi", "sapa")]

    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        migration.upgrade()  # a second run adds nothing

        copies = run("SELECT id FROM buses WHERE name = 'Sleeper Queen'").scalars().all()
        assert len(copies) == 1
        bus_of = dict(run("SELECT id, bus_id FROM trips").all())
        assert [bus_of[t] for t in central] == [copies[0]] * 2
        assert [bus_of[t] for t in others] == [bus] * 2
        thumb, images = run(
            "SELECT thumbnail_url, image_list_url FROM buses WHERE id = :i", i=copies[0]
        ).one()
        assert thumb.endswith("queen_38/2.jpg")
        assert "queen_38" in images and old_photo in images
        linked = run(
            "SELECT bus_service_id FROM bus_bus_service WHERE bus_id = :i", i=copies[0]
        )
        assert linked.scalars().all() == [service]

        migration.downgrade()
        bus_of = dict(run("SELECT id, bus_id FROM trips").all())
        assert [bus_of[t] for t in central + others] == [bus] * 4


@pytest.mark.asyncio
async def test_only_central_trips_move() -> None:
    from app.infrastructure.persistence.session import engine

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.run_sync(_check)
        finally:
            await transaction.rollback()
