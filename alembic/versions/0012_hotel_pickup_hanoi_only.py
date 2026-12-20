"""Hotel pickup only on routes departing from Hà Nội.

Revision ID: 0012_hotel_pickup_hanoi_only
Revises: 0011_booking_trash

Turns ``available_hotel_pickup`` off on every route whose departure province
is not Hà Nội (slug ``ha-noi``). Safe to re-run.
"""

from alembic import op

revision = "0012_hotel_pickup_hanoi_only"
down_revision = "0011_booking_trash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE routes SET available_hotel_pickup = 0 "
        "WHERE available_hotel_pickup = 1 AND (province_start_id IS NULL "
        "OR province_start_id NOT IN (SELECT id FROM provinces WHERE slug = 'ha-noi'))"
    )


def downgrade() -> None:
    # Data-only change; the previous flags are not recoverable.
    pass
