"""Add paid_amount / paid_via / paid_at / payment_note to bookings.

Revision ID: 0008_booking_paid_amount
Revises: 0007_district_types_timestamps

Lets admins record what was actually collected (discounts, QR bookings paid
in cash at the office). Each column is added only when missing.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0008_booking_paid_amount"
down_revision = "0007_district_types_timestamps"
branch_labels = None
depends_on = None

_TABLE = "bookings"
_COLUMNS = (
    ("paid_amount", sa.BigInteger()),
    ("paid_via", sa.String(32)),
    ("paid_at", sa.DateTime()),
    ("payment_note", sa.String(255)),
)


def _existing_columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name, type_ in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=True))
    # Bookings already marked paid: assume the full price was collected.
    op.execute(
        "UPDATE bookings SET paid_amount = total_price, "
        "paid_via = CASE WHEN payment_method = 'online_banking' "
        "THEN 'bank_transfer' ELSE 'cash' END "
        "WHERE payment_status = 'paid' AND paid_amount IS NULL"
    )


def downgrade() -> None:
    existing = _existing_columns()
    for name, _type in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
