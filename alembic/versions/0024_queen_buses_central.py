"""Queen coaches, with their photos, for the central Vietnam routes.

Revision ID: 0024_queen_buses_central
Revises: 0023_ai_prompt_settings

Photos belong to the bus type, and the existing types also serve Sapa and
Hà Giang. So the routes to or from Phong Nha, Huế, Đà Nẵng and Hội An get
their own copies of those types, and their trips move to the copies. Seats,
services, prices and times stay the same.

A database that has not been seeded yet is left alone.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0024_queen_buses_central"
down_revision = "0023_ai_prompt_settings"
branch_labels = None
depends_on = None

_DIR = "/assets/client/images/kingexpressbus"


def _photos(folder: str, *numbers: int) -> list[str]:
    return [f"{_DIR}/{folder}/{n}.jpg" for n in numbers]


# (existing bus name, new photos; the first one becomes the thumbnail)
BUSES = (
    ("Sleeper", _photos("queen_38", 2, 3, 1)),
    ("VIP 32 sleeper", _photos("queen_32", 3, 1, 2)),
    ("VIP 22 cabin single", _photos("queen_22", 3, 4, 1, 5, 2)),
    ("VIP 22 cabin double", _photos("queen_22", 3, 4, 1, 5, 2)),
)
SUFFIX = " Queen"
# Old photo that is the same shot as queen_32/3.
DUPLICATES = {f"{_DIR}/sleeper_vip_32/sleeper32-2.jpg"}

_CENTRAL_ROUTES = """
    SELECT r.id FROM routes r
    JOIN provinces a ON a.id = r.province_start_id
    JOIN provinces b ON b.id = r.province_end_id
    WHERE (a.slug IN ('phong-nha', 'hue', 'da-nang', 'hoi-an')
           OR b.slug IN ('phong-nha', 'hue', 'da-nang', 'hoi-an'))
      AND a.slug NOT IN ('sapa', 'ha-giang')
      AND b.slug NOT IN ('sapa', 'ha-giang')
"""


def _run(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _bus_id(name: str) -> int | None:
    return _run("SELECT id FROM buses WHERE name = :n ORDER BY id LIMIT 1", n=name).scalar()


def upgrade() -> None:
    for name, photos in BUSES:
        source = _bus_id(name)
        if source is None or _bus_id(name + SUFFIX) is not None:
            continue
        old = _run("SELECT image_list_url FROM buses WHERE id = :i", i=source).scalar()
        old = json.loads(old) if isinstance(old, str) else old or []
        images = photos + [url for url in old if url not in photos and url not in DUPLICATES]
        copy = _run(
            "INSERT INTO buses (name, model_name, seat_count, thumbnail_url, "
            "image_list_url, content, priority, created_at, updated_at) "
            "SELECT :name, model_name, seat_count, :thumb, :images, content, "
            "priority, NOW(), NOW() FROM buses WHERE id = :source",
            name=name + SUFFIX,
            thumb=photos[0],
            images=json.dumps(images),
            source=source,
        ).lastrowid
        _run(
            "INSERT INTO bus_bus_service (bus_id, bus_service_id) "
            "SELECT :copy, bus_service_id FROM bus_bus_service WHERE bus_id = :source",
            copy=copy,
            source=source,
        )
        _run(
            f"UPDATE trips SET bus_id = :copy, updated_at = NOW() "
            f"WHERE bus_id = :source AND route_id IN ({_CENTRAL_ROUTES})",
            copy=copy,
            source=source,
        )


def downgrade() -> None:
    for name, _ in BUSES:
        source, copy = _bus_id(name), _bus_id(name + SUFFIX)
        if source is None or copy is None:
            continue
        # Move the trips back first: deleting a bus cascades to its trips.
        _run("UPDATE trips SET bus_id = :source WHERE bus_id = :copy", source=source, copy=copy)
        _run("DELETE FROM buses WHERE id = :copy", copy=copy)
