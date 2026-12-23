"""Let a trip block cover every trip: trip_blocks.trip_id may be NULL.

Revision ID: 0017_trip_blocks_all_trips
Revises: 0016_tour_copy_stop_places

The column keeps whatever integer type the database has: databases that came
from Laravel use BIGINT UNSIGNED, and the foreign key needs an exact match.
"""

import sqlalchemy as sa
from alembic import op

revision = "0017_trip_blocks_all_trips"
down_revision = "0016_tour_copy_stop_places"
branch_labels = None
depends_on = None


def _set_nullable(nullable: bool) -> None:
    columns = sa.inspect(op.get_bind()).get_columns("trip_blocks")
    current = next(c for c in columns if c["name"] == "trip_id")
    op.alter_column(
        "trip_blocks", "trip_id", existing_type=current["type"], nullable=nullable
    )


def upgrade() -> None:
    _set_nullable(True)


def downgrade() -> None:
    op.execute("DELETE FROM trip_blocks WHERE trip_id IS NULL")
    _set_nullable(False)
