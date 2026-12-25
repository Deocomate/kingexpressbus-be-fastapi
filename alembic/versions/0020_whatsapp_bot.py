"""WhatsApp bot tables; the bot starts switched off.

Revision ID: 0020_whatsapp_bot
Revises: 0019_stop_map_locations
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_whatsapp_bot"
down_revision = "0019_stop_map_locations"
branch_labels = None
depends_on = None

_OPTS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
    )


def _create(name: str, *columns: sa.schema.SchemaItem) -> None:
    # A new database already has every table: the baseline creates all models.
    if not sa.inspect(op.get_bind()).has_table(name):
        op.create_table(name, *columns, *_timestamps(), **_OPTS)


def upgrade() -> None:
    _create(
        "whatsapp_settings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("mode", sa.String(8), nullable=False, server_default="off"),
        sa.Column("test_numbers", sa.Text(), nullable=False),
    )
    op.execute("INSERT IGNORE INTO whatsapp_settings (id, mode, test_numbers) VALUES (1, 'off', '')")
    _create(
        "whatsapp_conversations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("wa_id", sa.String(32), nullable=True, unique=True),
        sa.Column("user_id", sa.String(160, collation="utf8mb4_bin"), nullable=True, unique=True),
        sa.Column("profile_name", sa.String(255), nullable=True),
        sa.Column("status", sa.String(8), nullable=False, server_default="bot"),
        sa.Column("handoff_reason", sa.String(500), nullable=True),
        sa.Column("unread_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_message_at", sa.DateTime(), nullable=True, index=True),
        sa.Column("last_customer_at", sa.DateTime(), nullable=True),
        sa.Column("staff_notified_at", sa.DateTime(), nullable=True),
        sa.Column("reply_due_at", sa.DateTime(), nullable=True, index=True),
        sa.Column("locked_until", sa.DateTime(), nullable=True),
        sa.Column("reply_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    _create(
        "whatsapp_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "conversation_id",
            sa.BigInteger(),
            sa.ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("wa_message_id", sa.String(191, collation="utf8mb4_bin"), nullable=True, unique=True),
        sa.Column("sender", sa.String(16), nullable=False),
        sa.Column("type", sa.String(32), nullable=False, server_default="text"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="received"),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Index("ix_whatsapp_messages_conversation", "conversation_id", "id"),
    )
    _create(
        "whatsapp_ai_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "conversation_id",
            sa.BigInteger(),
            sa.ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.String(120), nullable=False, server_default=""),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("outcome", sa.String(32), nullable=False, server_default=""),
        sa.Column("run_at", sa.DateTime(), nullable=False, index=True),
    )


def downgrade() -> None:
    for table in (
        "whatsapp_ai_runs",
        "whatsapp_messages",
        "whatsapp_conversations",
        "whatsapp_settings",
    ):
        op.drop_table(table)
