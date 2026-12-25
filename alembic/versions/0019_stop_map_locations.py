"""Exact Google Maps link and coordinates for the company's points.

Revision ID: 0019_stop_map_locations
Revises: 0018_seed_message_templates

Adds ``map_url``, ``latitude`` and ``longitude`` to ``stops`` and fills them for
the ten places the company sent links for. Coordinates were read from those
links on 2026-12-25.

Several places are stored twice under slightly different names; both rows get the
link. Rows are matched by province and full name, never by a partial name, so
"210 Trần Quang Khải" and "Travel Agency Tam Cốc" stay as they are. A stop that
already has a link is skipped, so admin edits survive a re-run.
"""

import re
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = "0019_stop_map_locations"
down_revision = "0018_seed_message_templates"
branch_labels = None
depends_on = None

_TABLE = "stops"
_COLUMNS = (
    ("map_url", sa.String(1000)),
    ("latitude", sa.Double()),
    ("longitude", sa.Double()),
)

# (province slug, stop names, link, latitude, longitude)
PLACES = (
    (
        "sapa",  # Lào Cai has no province entry of its own
        ("Nhà Hàng Điểm Hẹn - Cốc San - Lào Cai",),
        "https://maps.app.goo.gl/xU8QaEUUrB7DsGJc7",
        22.4735992,
        103.9655516,
    ),
    (
        "sapa",
        # Sapa Cosy Hotel stands at this number; the office is there.
        ("458 Điện Biên Phủ", "458 Điện Biên Phủ - Sapa", "458 Điện Biên Phủ, bến xe Sapa"),
        "https://www.google.com/maps/place/Sapa+Cosy+Hotel/@22.3397484,103.8466998,17z/"
        "data=!3m1!4b1!4m9!3m8!1s0x36cd41bf44e78715:0x30ba7d4607ecf6d7!5m2!4m1!1i2!8m2"
        "!3d22.3397435!4d103.8492747!16s%2Fg%2F11s4z55g68",
        22.3397435,
        103.8492747,
    ),
    (
        "ha-noi",
        ("19 Hàng Thiếc",),
        "https://maps.app.goo.gl/gMgzUbMmNgHCpszG9",
        21.0335,
        105.8478889,
    ),
    (
        "ha-noi",
        ("208 Trần Quang Khải",),
        "https://maps.app.goo.gl/voFtY8mfhp1LPCaa9",
        21.0271897,
        105.8583772,
    ),
    (
        "ninh-binh",
        ("Mike's travel agency - Tam Cốc",),
        "https://maps.app.goo.gl/7CHNKdxAHuCrDpgS7",
        20.2169487,
        105.9446682,
    ),
    (
        "ninh-binh",
        ("Mr Khanh Travel Agency Ninh Bình",),
        "https://maps.app.goo.gl/dBSTCEdCrfcEUCEM7",
        20.2424864,
        105.9732763,
    ),
    (
        "phong-nha",
        ("Central Backpackers Hostel Phong Nha", "Central Backpacker Phong Nha"),
        "https://goo.gl/maps/8ajLq3mJzDEZMiqJA",
        17.6091221,
        106.313292,
    ),
    (
        "hue",
        ("07 Đội Cung - TP Huế", "07 Đội Cung - Huế"),
        "https://maps.app.goo.gl/9iD59a1UrNMH14V29",
        16.468937,
        107.5936496,
    ),
    (
        "da-nang",
        # Đà Nẵng has one point on this street; the site already maps both to no. 28.
        ("Số 28 đường 3/2 - TP Đà Nẵng", "Đường 3/2"),
        "https://maps.app.goo.gl/rVpo7iMNhKoVUCR16?g_st=com.google.maps.preview.copy",
        16.0843826,
        108.2214899,
    ),
    (
        "hoi-an",
        ("105 Tôn Đức Thắng - TP Hội An", "105 Tôn Đức Thắng"),
        "https://goo.gl/maps/3AVWJQTSAwPP1cjj7",
        15.8876449,
        108.3270552,
    ),
)


def name_key(name: str | None) -> str:
    """Name without accents, case, punctuation or spacing differences."""
    text = unicodedata.normalize("NFD", (name or "").lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def find_place(province_slug: str, stop_name: str | None):
    """(link, latitude, longitude) for a stop, or None when it is not listed."""
    key = name_key(stop_name)
    for slug, names, *place in PLACES:
        if slug == province_slug and key in {name_key(n) for n in names}:
            return tuple(place)
    return None


def _existing_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, type_ in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=True))

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT s.id, s.name, p.slug FROM stops s "
            "JOIN districts d ON d.id = s.district_id "
            "JOIN provinces p ON p.id = d.province_id WHERE s.map_url IS NULL"
        )
    ).all()
    for row in rows:
        place = find_place(row.slug, row.name)
        if place is None:
            continue
        bind.execute(
            sa.text(
                "UPDATE stops SET map_url = :url, latitude = :lat, longitude = :lng, "
                "updated_at = NOW() WHERE id = :id"
            ),
            {"url": place[0], "lat": place[1], "lng": place[2], "id": row.id},
        )


def downgrade() -> None:
    existing = _existing_columns()
    for name, _type in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
