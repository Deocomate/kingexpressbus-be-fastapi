"""Phones signed in to the admin Android app.

Revision ID: 0028_admin_devices
Revises: 0027_stop_addresses
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0028_admin_devices"
down_revision = "0027_stop_addresses"
branch_labels = None
depends_on = None

_TABLE = "admin_devices"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # A new database already has the table: the baseline creates all models.
    if inspector.has_table(_TABLE):
        return
    # Databases that came from Laravel have BIGINT UNSIGNED ids; a foreign key
    # needs an exact match.
    user_id = next(c["type"] for c in inspector.get_columns("users") if c["name"] == "id")
    op.create_table(
        _TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            mysql.BIGINT(unsigned=user_id.unsigned),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
