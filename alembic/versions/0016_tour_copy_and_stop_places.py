"""Replace leftover sample tour copy, and move three stops to where they are.

Revision ID: 0016_tour_copy_stop_places
Revises: 0015_hanoi_halong_route

* Tours seeded with sample text ("placeholder", "Tour mẫu") now have real
  itineraries that contradict it. The summary fields are rewritten from those
  itineraries. A field is only replaced while it still holds the sample value,
  so admin edits survive.
* "8 Võ Văn Kiệt – Sóc Sơn" and "Ngã Tư Nam Hồng" were filed under Sapa: they
  are in Hà Nội. "Cốc San" is in Lào Cai city, so it gets its own district; it
  stays in the Sapa province group, which has no separate Lào Cai entry.

Previous values are kept in ``bak_0016_*`` tables, which downgrade restores.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0016_tour_copy_stop_places"
down_revision = "0015_hanoi_halong_route"
branch_labels = None
depends_on = None

BAK_TOURS = "bak_0016_tours"
BAK_STOPS = "bak_0016_stops"
COLUMNS = ("short_description", "description", "highlights", "includes", "excludes")
SAMPLE_MARKS = ("placeholder", "tour mẫu")

_BUS = "Xe giường nằm khứ hồi Hà Nội - Sa Pa"
_TRANSFER = "Xe đưa đón theo chương trình"
_GUIDE = "Hướng dẫn viên nói tiếng Anh"
_MEALS = "Bữa ăn theo lịch trình"
_EXTRAS = ["Đồ uống", "Chi phí cá nhân khác"]

# slug -> column -> (sample list to replace or None, new value)
TOURS = {
    "fansipan-day-trip": {
        "short_description": (
            None,
            "Đi xe giường nằm đêm từ Hà Nội, trekking qua các bản quanh Sa Pa, tối hôm sau về lại Hà Nội.",
        ),
        "includes": (None, [_BUS, _TRANSFER, _GUIDE, _MEALS, "Vé vào cổng"]),
        "excludes": (
            ["Bữa ăn", "Chi phí cá nhân", "Bảo hiểm du lịch"],
            ["VAT 8%", *_EXTRAS],
        ),
    },
    "cat-cat-village": {
        "description": (
            None,
            "<p>Hai ngày đi bộ qua Ý Linh Hồ, Lao Chải, Tả Van và Giàng Tả Chải, "
            "ngủ một đêm ở homestay.</p>",
        ),
        "highlights": (
            ["Bản Cat Cat", "Thác nước", "Văn hóa dân tộc"],
            ["Ý Linh Hồ - Lao Chải - Tả Van", "Giàng Tả Chải", "Một đêm ở homestay"],
        ),
        "includes": (
            None,
            [_BUS, _TRANSFER, "Một đêm ở homestay", _GUIDE, _MEALS, "Vé vào cổng"],
        ),
        "excludes": (
            ["Bữa ăn", "Đưa đón ngoài Sa Pa"],
            ["VAT 8%", "Phòng đơn", *_EXTRAS],
        ),
    },
    "sapa-city-ham-rong": {
        "short_description": (
            None,
            "Hai ngày một đêm ở khách sạn, thăm bản Cát Cát và một điểm tự chọn quanh Sa Pa.",
        ),
        "description": (None, None),
        "highlights": (
            ["Nhà thờ đá", "Chợ Sa Pa", "Hàm Rồng"],
            ["Bản Cát Cát", "Ngày hai chọn một: núi Hàm Rồng, Moana hoặc Lao Chải - Tả Van"],
        ),
        "includes": (
            None,
            [
                _BUS,
                _TRANSFER,
                "Một đêm khách sạn (2 - 3 người/phòng)",
                _GUIDE,
                _MEALS,
                "Vé vào cổng, cáp treo theo lịch trình",
            ],
        ),
        "excludes": (
            ["Bữa ăn", "Mua sắm cá nhân"],
            ["VAT 8%", "Phòng đơn", *_EXTRAS],
        ),
    },
}


def is_sample(current, sample_list) -> bool:
    """Whether a tour field still holds seeded sample content."""
    if current is None:
        return False
    if sample_list is not None:
        value = json.loads(current) if isinstance(current, str) else current
        return value == sample_list
    text = current if isinstance(current, str) else json.dumps(current, ensure_ascii=False)
    return any(mark in text.lower() for mark in SAMPLE_MARKS)


def _update_tours(bind) -> None:
    for slug, fields in TOURS.items():
        row = bind.execute(
            sa.text(f"SELECT id, {', '.join(COLUMNS)} FROM tours WHERE slug = :s"), {"s": slug}
        ).mappings().first()
        if row is None:
            continue
        for column, (sample_list, new) in fields.items():
            if not is_sample(row[column], sample_list):
                continue
            value = json.dumps(new, ensure_ascii=False) if isinstance(new, list) else new
            bind.execute(
                sa.text(f"UPDATE tours SET {column} = :v, updated_at = NOW() WHERE id = :i"),
                {"v": value, "i": row["id"]},
            )


def _move_stops(bind) -> None:
    def scalar(sql: str, **params):
        return bind.execute(sa.text(sql), params).scalar()

    sapa = scalar("SELECT id FROM provinces WHERE slug = 'sapa'")
    hanoi_district = scalar(
        "SELECT d.id FROM districts d JOIN provinces p ON p.id = d.province_id "
        "WHERE p.slug = 'ha-noi' ORDER BY d.id LIMIT 1"
    )
    if sapa is None or hanoi_district is None:
        return

    def move(name_like: str, district_id: int) -> None:
        bind.execute(
            sa.text(
                "UPDATE stops s JOIN districts d ON d.id = s.district_id "
                "SET s.district_id = :to, s.updated_at = NOW() "
                "WHERE d.province_id = :sapa AND s.name LIKE :name"
            ),
            {"to": district_id, "sapa": sapa, "name": name_like},
        )

    move("8 Võ Văn Kiệt%", hanoi_district)
    move("Ngã Tư Nam Hồng%", hanoi_district)

    coc_san = scalar(
        "SELECT s.id FROM stops s JOIN districts d ON d.id = s.district_id "
        "WHERE d.province_id = :p AND s.name LIKE '%Cốc San%' LIMIT 1",
        p=sapa,
    )
    if coc_san is None:
        return
    lao_cai = scalar("SELECT id FROM districts WHERE slug = 'thanh-pho-lao-cai'")
    if lao_cai is None:
        lao_cai = bind.execute(
            sa.text(
                "INSERT INTO districts (province_id, district_type_id, name, slug, title, "
                "description, priority, created_at, updated_at) "
                "SELECT :p, district_type_id, 'Thành Phố Lào Cai', 'thanh-pho-lao-cai', "
                "'Thành Phố Lào Cai', 'Các điểm đón trả tại Thành Phố Lào Cai', 0, NOW(), NOW() "
                "FROM districts WHERE province_id = :p ORDER BY id LIMIT 1"
            ),
            {"p": sapa},
        ).lastrowid
    move("%Cốc San%", lao_cai)


def upgrade() -> None:
    bind = op.get_bind()
    # Before any row changes: CREATE TABLE commits implicitly in MySQL.
    op.execute(
        f"CREATE TABLE IF NOT EXISTS {BAK_TOURS} AS SELECT id, {', '.join(COLUMNS)} FROM tours"
    )
    op.execute(f"CREATE TABLE IF NOT EXISTS {BAK_STOPS} AS SELECT id, district_id FROM stops")
    _update_tours(bind)
    _move_stops(bind)


def downgrade() -> None:
    # Restores tour copy and stop places; the empty Lào Cai district stays.
    sets = ", ".join(f"t.{c} = b.{c}" for c in COLUMNS)
    op.execute(f"UPDATE tours t JOIN {BAK_TOURS} b ON b.id = t.id SET {sets}")
    op.execute(
        f"UPDATE stops s JOIN {BAK_STOPS} b ON b.id = s.id "
        "JOIN districts d ON d.id = b.district_id SET s.district_id = b.district_id"
    )
    op.drop_table(BAK_TOURS)
    op.drop_table(BAK_STOPS)
