"""Add payment_deadline_at / payment_reminder_sent_at to bookings.

Revision ID: 0009_booking_payment_deadline
Revises: 0008_booking_paid_amount

The bank-transfer deadline now depends on how close the trip is (6h, or 2h
when departure is under 24h away), so it is computed once at confirmation and
stored. Bookings already waiting keep their old 15-minute deadline.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0009_booking_payment_deadline"
down_revision = "0008_booking_paid_amount"
branch_labels = None
depends_on = None

_TABLE = "bookings"
_COLUMNS = ("payment_deadline_at", "payment_reminder_sent_at")


def _existing_columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE bookings SET payment_deadline_at = "
        "DATE_ADD(confirmed_at, INTERVAL 15 MINUTE) "
        "WHERE payment_method = 'online_banking' AND status = 'confirmed' "
        "AND payment_status <> 'paid' AND confirmed_at IS NOT NULL "
        "AND payment_deadline_at IS NULL"
    )


def downgrade() -> None:
    existing = _existing_columns()
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
