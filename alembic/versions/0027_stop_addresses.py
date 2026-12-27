"""Real street address for each stop, and coordinates for more of them.

Revision ID: 0027_stop_addresses
Revises: 0026_assistant_steps

Most stops repeat their name as address, so guests saw "Mr Khanh Travel Agency"
with no house number. Addresses and coordinates come from the Google Maps entry
of each place, read on 2026-12-27.

Only an address that is empty or says the same as the name is replaced, and only
missing coordinates are filled, so admin edits survive. Places whose pin is just
the right area (Nội Bài T1, Bầu, 100 Trần Phú, Tuần Châu) get no coordinates.
"Travel Agency Tam Cốc" is Mike's travel agency (confirmed by the company), so it
gets the same point and Google Maps link.
"""

import re
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = "0027_stop_addresses"
down_revision = "0026_assistant_steps"
branch_labels = None
depends_on = None

# (stop names, address, (latitude, longitude) or None)
PLACES = (
    (("19 Hàng Thiếc",), "19 Hàng Thiếc, Hoàn Kiếm, Hà Nội", None),
    (("208 Trần Quang Khải",), "208 Trần Quang Khải, Hoàn Kiếm, Hà Nội", None),
    (
        ("210 Trần Quang Khải",),
        "210 Trần Quang Khải, Hoàn Kiếm, Hà Nội",
        (21.0270737, 105.8583899),
    ),
    (
        ("14 Hoàng Quốc Việt – Cầu Giấy",),
        "14 Hoàng Quốc Việt, Nghĩa Đô, Hà Nội",
        (21.046252, 105.803721),
    ),
    (
        ("CV Hòa Bình - Bắc Từ Liêm",),
        "Công viên Hòa Bình, đường Phạm Văn Đồng, Hà Nội",
        (21.0628406, 105.7890773),
    ),
    (("Buýt Bầu Kim Chung - Đông Anh",), "Thôn Bầu, Kim Chung, Đông Anh, Hà Nội", None),
    (
        ("Ngã Tư Nam Hồng - Đông Anh",),
        "Ngã tư Nam Hồng, QL23, Đông Anh, Hà Nội",
        (21.1600352, 105.7836789),
    ),
    (
        ("8 Võ Văn Kiệt – Sóc Sơn",),
        "8 Võ Văn Kiệt, Sóc Sơn, Hà Nội",
        (21.2188527, 105.7835317),
    ),
    (("Sân bay Nội Bài (Nội địa - Arrival E2)",), "Nhà ga T1, sân bay Nội Bài, Hà Nội", None),
    (
        ("Sân bay Nội Bài (Quốc tế - Cột số 01)", "Sân bay Nội Bài (Quốc tế - Cột số 19)"),
        "Nhà ga T2, sân bay Nội Bài, Hà Nội",
        (21.2169361, 105.7938026),
    ),
    (
        ("458 Điện Biên Phủ", "458 Điện Biên Phủ - Sapa", "458 Điện Biên Phủ, bến xe Sapa"),
        "458 Điện Biên Phủ, Sa Pa, Lào Cai",
        None,
    ),
    (("Nhà Hàng Điểm Hẹn - Cốc San - Lào Cai",), "Km 5 QL4D, Cốc San, Lào Cai", None),
    (
        ("Mr Khanh Travel Agency Ninh Bình",),
        "Số 2a đường 27/7, Hoa Lư, Ninh Bình",
        None,
    ),
    (
        ("Mike's travel agency - Tam Cốc",),
        "Đường Tam Cốc, Nam Hoa Lư, Ninh Bình",
        None,
    ),
    (
        ("Travel Agency Tam Cốc",),
        # The sign at the door says Mike's, so guests need that name too.
        "Mike's Travel Agency, đường Tam Cốc, Nam Hoa Lư, Ninh Bình",
        (20.2169487, 105.9446682),
    ),
    (
        ("Tam Cốc Boat Station",),
        "Bến thuyền Tam Cốc, Ninh Bình",
        (20.2163242, 105.9374664),
    ),
    (
        ("Tràng An Boat Station",),
        "Bến thuyền Tràng An, Ninh Bình",
        (20.2531292, 105.918861),
    ),
    (
        ("Central Backpackers Hostel Phong Nha", "Central Backpacker Phong Nha"),
        "Xuân Tiến, Phong Nha, Quảng Trị",
        None,
    ),
    (("07 Đội Cung - TP Huế", "07 Đội Cung - Huế"), "07 Đội Cung, Thuận Hóa, Huế", None),
    (
        ("Số 28 đường 3/2 - TP Đà Nẵng", "Đường 3/2"),
        "28 đường 3 Tháng 2, Hải Châu, Đà Nẵng",
        None,
    ),
    (
        ("105 Tôn Đức Thắng - TP Hội An", "105 Tôn Đức Thắng"),
        "105 Tôn Đức Thắng, Hội An",
        None,
    ),
    (("100 Trần Phú Hà Giang",), "100 Trần Phú, TP Hà Giang", None),
    (("Bến xe Hà Giang",), "Bến xe khách Hà Giang, TP Hà Giang", (22.8014282, 104.9776895)),
    (("217 Một Tháng Tư",), "217 Một Tháng Tư, Cát Bà, Hải Phòng", (20.7249748, 107.0490968)),
    (("Tuần Châu Harbor",), "Cảng Tuần Châu, Hạ Long, Quảng Ninh", None),
)

# Google Maps links, by stop name
LINKS = {"Travel Agency Tam Cốc": "https://maps.app.goo.gl/7CHNKdxAHuCrDpgS7"}


def name_key(name: str | None) -> str:
    """Name without accents, case, punctuation or spacing differences."""
    text = unicodedata.normalize("NFD", (name or "").lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


_BY_KEY = {name_key(n): (address, point) for names, address, point in PLACES for n in names}
_LINK_BY_KEY = {name_key(n): url for n, url in LINKS.items()}


def changes_for(name, address, latitude, longitude, map_url) -> dict:
    """Columns to update for one stop; empty when there is nothing to add."""
    place = _BY_KEY.get(name_key(name))
    if place is None:
        return {}
    new_address, point = place
    changes = {}
    if name_key(address) in ("", name_key(name)):
        changes["address"] = new_address
    if point and latitude is None and longitude is None:
        changes["latitude"], changes["longitude"] = point
        link = _LINK_BY_KEY.get(name_key(name))
        if link and not map_url:
            changes["map_url"] = link
    return changes


_STOPS = sa.table(
    "stops",
    sa.column("id"),
    sa.column("name"),
    sa.column("address"),
    sa.column("latitude"),
    sa.column("longitude"),
    sa.column("map_url"),
    sa.column("updated_at"),
)


def upgrade() -> None:
    bind = op.get_bind()
    c = _STOPS.c
    for row in bind.execute(
        sa.select(c.id, c.name, c.address, c.latitude, c.longitude, c.map_url)
    ).all():
        changes = changes_for(
            row.name, row.address, row.latitude, row.longitude, row.map_url
        )
        if changes:
            bind.execute(
                _STOPS.update()
                .where(c.id == row.id)
                .values(**changes, updated_at=sa.func.now())
            )


def downgrade() -> None:
    """Data only: the fuller addresses stay valid for the older code."""
