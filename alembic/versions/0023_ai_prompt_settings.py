"""Staff-written rules of the copy-paste AI prompt.

Revision ID: 0023_ai_prompt_settings
Revises: 0022_whatsapp_status
"""

import sqlalchemy as sa
from alembic import op

revision = "0023_ai_prompt_settings"
down_revision = "0022_whatsapp_status"
branch_labels = None
depends_on = None

_TABLE = "ai_prompt_settings"


def upgrade() -> None:
    # A new database already has the table: the baseline creates all models.
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=False),
            sa.Column("house_rules", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_unicode_ci",
        )


def downgrade() -> None:
    op.drop_table(_TABLE)
