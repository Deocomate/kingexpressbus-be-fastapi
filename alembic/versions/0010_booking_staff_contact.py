"""Add staff_note / contacted_by / contacted_at to bookings.

Revision ID: 0010_booking_staff_contact
Revises: 0009_booking_payment_deadline

Internal (admin-only) follow-up: who messaged the customer, when, and a
free-text note, so staff sharing the booking list don't contact a customer
twice.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0010_booking_staff_contact"
down_revision = "0009_booking_payment_deadline"
branch_labels = None
depends_on = None

_TABLE = "bookings"
_COLUMNS = (
    ("staff_note", sa.Text()),
    ("contacted_by", sa.String(64)),
    ("contacted_at", sa.DateTime()),
)


def _existing_columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, type_ in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    existing = _existing_columns()
    for name, _type in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
