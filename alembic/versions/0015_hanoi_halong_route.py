"""Hà Nội - Hạ Long route with two daily limousine trips (06:40, 07:40).

Revision ID: 0015_hanoi_halong_route
Revises: 0014_message_templates

Only inserts what is missing, so admin edits survive a re-run. A database that
has not been seeded yet (no Hà Nội or no limousine) is left alone.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0015_hanoi_halong_route"
down_revision = "0014_message_templates"
branch_labels = None
depends_on = None

IMAGE = "/assets/client/images/city_imgs/cat-ba.jpg"
PRICE = 320000
TRIPS = (("06:40:00", "09:10:00"), ("07:40:00", "10:10:00"))
CONTENT = (
    "<p><strong>Hà Nội - Hạ Long</strong></p>"
    "<p>Khung giờ: 06:40 - 09:10, 07:40 - 10:10 hằng ngày</p>"
    "<p>Điểm đón: 19 Hàng Thiếc; 208 Trần Quang Khải; khách sạn trong phố cổ Hà Nội</p>"
    "<p>Điểm trả: Cảng Tuần Châu; Bãi Cháy</p>"
    "<p>Giá vé: 320.000 VND, xe Limousine</p>"
)


def _scalar(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params).scalar()


def _insert(table: str, **values) -> int:
    columns = ", ".join(values)
    binds = ", ".join(f":{name}" for name in values)
    return op.get_bind().execute(
        sa.text(
            f"INSERT INTO {table} ({columns}, created_at, updated_at) "
            f"VALUES ({binds}, NOW(), NOW())"
        ),
        values,
    ).lastrowid


def _stop(province_id: int, name: str) -> int | None:
    return _scalar(
        "SELECT s.id FROM stops s JOIN districts d ON d.id = s.district_id "
        "WHERE d.province_id = :p AND s.name = :n ORDER BY s.id LIMIT 1",
        p=province_id,
        n=name,
    )


def upgrade() -> None:
    hanoi = _scalar("SELECT id FROM provinces WHERE slug = 'ha-noi'")
    tuan_chau = _scalar("SELECT id FROM provinces WHERE slug = 'tuan-chau'")
    bus = _scalar("SELECT id FROM buses WHERE name = 'Limousine' ORDER BY id LIMIT 1")
    if hanoi is None or tuan_chau is None or bus is None:
        return

    known_stops = [
        (_stop(hanoi, "19 Hàng Thiếc"), "pickup"),
        (_stop(hanoi, "208 Trần Quang Khải"), "pickup"),
        (_stop(tuan_chau, "Tuần Châu Harbor"), "dropoff"),
    ]
    if any(stop is None for stop, _ in known_stops):
        # Fail the deploy rather than sell tickets with a stop missing.
        raise RuntimeError("Hà Nội - Hạ Long: a pickup or drop-off stop was not found")

    halong = _scalar("SELECT id FROM provinces WHERE slug = 'ha-long'")
    if halong is None:
        halong = _insert(
            "provinces",
            name="Hạ Long",
            slug="ha-long",
            title="Vé xe khách đi Hạ Long",
            description="Đặt vé xe limousine chất lượng cao đi Hạ Long cùng King Express Bus.",
            thumbnail_url=IMAGE,
            image_list_url=json.dumps([IMAGE]),
            priority=6,
        )
    district = _scalar(
        "SELECT id FROM districts WHERE province_id = :p ORDER BY id LIMIT 1", p=halong
    )
    if district is None:
        district = _insert(
            "districts",
            province_id=halong,
            district_type_id=_scalar(
                "SELECT district_type_id FROM districts WHERE province_id = :p LIMIT 1",
                p=tuan_chau,
            ),
            name="Thành Phố Hạ Long",
            slug="thanh-pho-ha-long",
            title="Thành Phố Hạ Long",
            description="Các điểm đón trả tại Thành Phố Hạ Long",
            priority=0,
        )
    bai_chay = _stop(halong, "Bãi Cháy") or _insert(
        "stops", district_id=district, name="Bãi Cháy", address="Bãi Cháy, Hạ Long", priority=0
    )

    if _scalar("SELECT id FROM routes WHERE slug = 'ha-noi-ha-long'") is not None:
        return
    route = _insert(
        "routes",
        province_start_id=hanoi,
        province_end_id=halong,
        name="Hà Nội - Hạ Long",
        slug="ha-noi-ha-long",
        title="Vé xe Hà Nội - Hạ Long",
        description="Đặt vé xe limousine chất lượng cao tuyến Hà Nội - Hạ Long",
        duration="2h 30m",
        price_default=PRICE,
        thumbnail_url=IMAGE,
        image_list_url=json.dumps([IMAGE]),
        content=CONTENT,
        available_hotel_pickup=True,
        priority=785,
    )
    for position, (stop, stop_type) in enumerate([*known_stops, (bai_chay, "dropoff")]):
        _insert("route_stops", route_id=route, stop_id=stop, stop_type=stop_type, priority=10 - position)
    for start, end in TRIPS:
        _insert(
            "trips",
            bus_id=bus,
            route_id=route,
            start_time=start,
            end_time=end,
            price=PRICE,
            is_active=True,
            priority=0,
        )


def downgrade() -> None:
    # Deleting the route would cascade to its trips and customers' bookings.
    pass
