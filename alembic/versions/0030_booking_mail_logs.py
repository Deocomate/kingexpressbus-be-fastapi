"""Email history per booking (mail_jobs rows are deleted once sent).

Revision ID: 0030_booking_mail_logs
Revises: 0029_booking_extra_tickets
"""

import sqlalchemy as sa

from alembic import op

revision = "0030_booking_mail_logs"
down_revision = "0029_booking_extra_tickets"
branch_labels = None
depends_on = None

_TABLE = "booking_mail_logs"


def upgrade() -> None:
    # A new database already has the table: the baseline creates all models.
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("booking_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("recipient", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
