"""Several ticket types in one booking (2 double cabins + 1 single cabin).

Revision ID: 0029_booking_extra_tickets
Revises: 0028_admin_devices
"""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "0029_booking_extra_tickets"
down_revision = "0028_admin_devices"
branch_labels = None
depends_on = None

_TABLE = "booking_extra_tickets"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # A new database already has the table: the baseline creates all models.
    if inspector.has_table(_TABLE):
        return

    def id_type(table: str) -> mysql.BIGINT:
        # Databases that came from Laravel have BIGINT UNSIGNED ids; a foreign
        # key needs an exact match.
        found = next(c["type"] for c in inspector.get_columns(table) if c["name"] == "id")
        return mysql.BIGINT(unsigned=found.unsigned)

    op.create_table(
        _TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "booking_id",
            id_type("bookings"),
            sa.ForeignKey("bookings.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "trip_id",
            id_type("trips"),
            sa.ForeignKey("trips.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("base_unit_price", sa.BigInteger(), nullable=False),
        sa.Column("surcharge_unit", sa.BigInteger(), nullable=False),
        sa.Column("final_unit_price", sa.BigInteger(), nullable=False),
        sa.Column("bus_name", sa.String(1000), nullable=False),
        sa.Column("bus_model_name", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
