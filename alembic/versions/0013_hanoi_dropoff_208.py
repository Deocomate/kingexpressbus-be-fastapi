"""Routes arriving in Hà Nội drop off only at 208 Trần Quang Khải.

Revision ID: 0013_hanoi_dropoff_208
Revises: 0012_hotel_pickup_hanoi_only

For every route whose arrival province is Hà Nội (slug ``ha-noi``):

* the only drop-off stop becomes 208 Trần Quang Khải;
* a "both" stop becomes pickup-only, and the "khách sạn phố cổ" pseudo-stop is
  removed (Old Quarter hotels are served on trips departing Hà Nội only);
* the "Điểm trả: ..." line in the route content is rewritten to match.

Safe to re-run. Existing bookings keep the stop they were made with. The previous
stops and contents are kept in ``bak_0013_*`` tables, which downgrade restores.
This sets the default; admins can still add other stops afterwards.
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "0013_hanoi_dropoff_208"
down_revision = "0012_hotel_pickup_hanoi_only"
branch_labels = None
depends_on = None

BAK_STOPS = "bak_0013_route_stops"
BAK_ROUTES = "bak_0013_routes"
DROPOFF_NAME = "208 Trần Quang Khải"
OLD_QUARTER = "phố cổ"
_DROPOFF_LINE = re.compile(r"(Điểm trả:\s*)[^<]*")


def rewrite_dropoff_line(content: str | None) -> str | None:
    if not content:
        return content
    return _DROPOFF_LINE.sub(rf"\g<1>{DROPOFF_NAME}", content)


def _dropoff_stop_id(bind, hanoi_id: int) -> int | None:
    stop_id = bind.execute(
        sa.text(
            "SELECT s.id FROM stops s JOIN districts d ON d.id = s.district_id "
            "WHERE d.province_id = :p AND s.name LIKE :name ORDER BY s.id LIMIT 1"
        ),
        {"p": hanoi_id, "name": f"{DROPOFF_NAME}%"},
    ).scalar()
    if stop_id is not None:
        return stop_id
    district_id = bind.execute(
        sa.text("SELECT id FROM districts WHERE province_id = :p ORDER BY id LIMIT 1"),
        {"p": hanoi_id},
    ).scalar()
    if district_id is None:
        return None
    return bind.execute(
        sa.text(
            "INSERT INTO stops (district_id, name, address, priority, created_at, updated_at) "
            "VALUES (:d, :name, :name, 0, NOW(), NOW())"
        ),
        {"d": district_id, "name": DROPOFF_NAME},
    ).lastrowid


def upgrade() -> None:
    bind = op.get_bind()
    hanoi_id = bind.execute(
        sa.text("SELECT id FROM provinces WHERE slug = 'ha-noi'")
    ).scalar()
    if hanoi_id is None:
        return
    routes = bind.execute(
        sa.text("SELECT id, content FROM routes WHERE province_end_id = :p"),
        {"p": hanoi_id},
    ).all()
    if not routes:
        return
    target = _dropoff_stop_id(bind, hanoi_id)
    if target is None:
        return

    # Before any row changes: CREATE TABLE commits implicitly in MySQL.
    op.execute(
        f"CREATE TABLE IF NOT EXISTS {BAK_STOPS} AS SELECT rs.* FROM route_stops rs "
        "JOIN routes r ON r.id = rs.route_id "
        f"WHERE r.province_end_id = {int(hanoi_id)}"
    )
    op.execute(
        f"CREATE TABLE IF NOT EXISTS {BAK_ROUTES} AS SELECT id, content FROM routes "
        f"WHERE province_end_id = {int(hanoi_id)}"
    )

    for route_id, content in routes:
        rows = bind.execute(
            sa.text(
                "SELECT rs.id, rs.stop_id, rs.stop_type, rs.priority, s.name "
                "FROM route_stops rs JOIN stops s ON s.id = rs.stop_id "
                "WHERE rs.route_id = :r"
            ),
            {"r": route_id},
        ).all()
        has_target = False
        for row in rows:
            if row.stop_id == target and row.stop_type != "pickup" and not has_target:
                has_target = True
            elif row.stop_type == "dropoff" or OLD_QUARTER in row.name.lower():
                bind.execute(sa.text("DELETE FROM route_stops WHERE id = :i"), {"i": row.id})
            elif row.stop_type == "both":
                bind.execute(
                    sa.text("UPDATE route_stops SET stop_type = 'pickup' WHERE id = :i"),
                    {"i": row.id},
                )
        if not has_target:
            bind.execute(
                sa.text(
                    "INSERT INTO route_stops "
                    "(route_id, stop_id, stop_type, priority, created_at, updated_at) "
                    "VALUES (:r, :s, 'dropoff', :p, NOW(), NOW())"
                ),
                {"r": route_id, "s": target, "p": max((r.priority for r in rows), default=0) + 1},
            )
        new_content = rewrite_dropoff_line(content)
        if new_content != content:
            bind.execute(
                sa.text("UPDATE routes SET content = :c WHERE id = :r"),
                {"c": new_content, "r": route_id},
            )


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(BAK_ROUTES):
        return
    op.execute(
        f"DELETE FROM route_stops WHERE route_id IN (SELECT id FROM {BAK_ROUTES})"
    )
    op.execute(
        f"INSERT INTO route_stops SELECT b.* FROM {BAK_STOPS} b "
        "JOIN routes r ON r.id = b.route_id JOIN stops s ON s.id = b.stop_id"
    )
    op.execute(
        f"UPDATE routes r JOIN {BAK_ROUTES} b ON b.id = r.id SET r.content = b.content"
    )
    op.drop_table(BAK_STOPS)
    op.drop_table(BAK_ROUTES)
