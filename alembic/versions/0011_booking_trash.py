"""Add deleted_at / deleted_by / deleted_from_status to bookings (trash).

Revision ID: 0011_booking_trash
Revises: 0010_booking_staff_contact

Admins can move bookings (e.g. duplicates) to a trash and restore them.
A trashed booking is also set to ``cancelled`` so seat counts, revenue and
payment sweeps ignore it; ``deleted_from_status`` is what restore returns to.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0011_booking_trash"
down_revision = "0010_booking_staff_contact"
branch_labels = None
depends_on = None

_TABLE = "bookings"
_COLUMNS = (
    ("deleted_at", sa.DateTime()),
    ("deleted_by", sa.String(64)),
    ("deleted_from_status", sa.String(32)),
)


def _existing_columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, type_ in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=True))
    indexes = {i["name"] for i in inspect(op.get_bind()).get_indexes(_TABLE)}
    if "ix_bookings_deleted_at" not in indexes:
        op.create_index("ix_bookings_deleted_at", _TABLE, ["deleted_at"])


def downgrade() -> None:
    indexes = {i["name"] for i in inspect(op.get_bind()).get_indexes(_TABLE)}
    if "ix_bookings_deleted_at" in indexes:
        op.drop_index("ix_bookings_deleted_at", table_name=_TABLE)
    existing = _existing_columns()
    for name, _type in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
