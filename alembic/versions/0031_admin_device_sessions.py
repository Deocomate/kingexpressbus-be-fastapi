"""Web sign-ins join admin_devices: kind, expiry, IP address and location.

Revision ID: 0031_admin_device_sessions
Revises: 0030_booking_mail_logs
"""

import sqlalchemy as sa

from alembic import op

revision = "0031_admin_device_sessions"
down_revision = "0030_booking_mail_logs"
branch_labels = None
depends_on = None

_TABLE = "admin_devices"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("kind", sa.String(16), nullable=False, server_default="app"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("accuracy_m", sa.Integer(), nullable=True),
        sa.Column("located_at", sa.DateTime(), nullable=True),
    ]


def upgrade() -> None:
    # A new database already has the columns: the baseline creates all models.
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    for column in _columns():
        if column.name not in existing:
            op.add_column(_TABLE, column)


def downgrade() -> None:
    for column in _columns():
        op.drop_column(_TABLE, column.name)
