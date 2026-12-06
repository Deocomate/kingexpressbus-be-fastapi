"""Add created_at / updated_at to district_types.

Revision ID: 0007_district_types_timestamps
Revises: 0006_hotels_and_tours

The legacy Laravel `district_types` table has no timestamp columns, while the
model uses TimestampMixin. Databases built by the baseline `create_all` already
have them, so each column is added only when missing.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0007_district_types_timestamps"
down_revision = "0006_hotels_and_tours"
branch_labels = None
depends_on = None

_TABLE = "district_types"
_COLUMNS = ("created_at", "updated_at")


def _existing_columns() -> set[str]:
    return {c["name"] for c in inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(
                _TABLE,
                sa.Column(
                    name,
                    sa.DateTime(),
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                    nullable=True,
                ),
            )


def downgrade() -> None:
    existing = _existing_columns()
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
