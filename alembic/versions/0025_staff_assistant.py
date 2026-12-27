"""Staff assistant (OpenRouter setup, chat, action log) and per-trip surcharges.

Revision ID: 0025_staff_assistant
Revises: 0024_queen_buses_central

Databases that came from Laravel have BIGINT UNSIGNED ids, and a foreign key
needs an exact match, so each one copies the type of the id it points to.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0025_staff_assistant"
down_revision = "0024_queen_buses_central"
branch_labels = None
depends_on = None

_TABLES = [
    "holiday_surcharge_trips",
    "assistant_settings",
    "assistant_sessions",
    "assistant_messages",
    "assistant_actions",
]


def _id(**kwargs) -> sa.Column:
    return sa.Column("id", sa.BigInteger(), primary_key=True, **kwargs)


def _ref(name: str, target: str, ondelete: str, nullable: bool = False) -> sa.Column:
    columns = sa.inspect(op.get_bind()).get_columns(target)
    unsigned = next(c["type"] for c in columns if c["name"] == "id").unsigned
    return sa.Column(
        name,
        mysql.BIGINT(unsigned=unsigned),
        sa.ForeignKey(f"{target}.id", ondelete=ondelete),
        nullable=nullable,
    )


def _stamps(created: bool = True) -> list[sa.Column]:
    names = ["created_at", "updated_at"] if created else ["updated_at"]
    return [sa.Column(n, sa.DateTime(), server_default=sa.func.now()) for n in names]


def upgrade() -> None:
    # A new database already has the tables: the baseline creates all models.
    if sa.inspect(op.get_bind()).has_table("assistant_settings"):
        return

    def create(name: str, *columns) -> None:
        op.create_table(
            name, *columns, mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci"
        )

    create(
        "holiday_surcharge_trips",
        _id(autoincrement=True),
        _ref("holiday_surcharge_id", "holiday_surcharges", "CASCADE"),
        _ref("trip_id", "trips", "CASCADE"),
        sa.Column("trip_surcharge_amount", sa.BigInteger(), nullable=False),
        *_stamps(),
    )
    create(
        "assistant_settings",
        _id(autoincrement=False),
        sa.Column("api_key_encrypted", sa.Text(), nullable=False),
        sa.Column("model", sa.String(160), nullable=False),
        sa.Column("fallback_model", sa.String(160), nullable=False),
        sa.Column("daily_budget_usd", sa.Numeric(8, 2), nullable=False),
        sa.Column("confirm_mode", sa.String(8), nullable=False),
        *_stamps(),
    )
    create(
        "assistant_sessions",
        _id(autoincrement=True),
        _ref("user_id", "users", "CASCADE"),
        sa.Column("turns", sa.Integer(), nullable=False),
        sa.Column("last_at", sa.DateTime(), nullable=False),
        *_stamps(),
        sa.Index("ix_assistant_sessions_user", "user_id", "id"),
    )
    create(
        "assistant_messages",
        _id(autoincrement=True),
        _ref("session_id", "assistant_sessions", "CASCADE"),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("is_error", sa.Boolean(), nullable=False),
        sa.Column("tables", sa.JSON(), nullable=True),
        sa.Column("model", sa.String(160), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        *_stamps(created=False),
        sa.Index("ix_assistant_messages_session", "session_id", "id"),
    )
    create(
        "assistant_actions",
        _id(autoincrement=True),
        _ref("message_id", "assistant_messages", "SET NULL", nullable=True),
        _ref("user_id", "users", "SET NULL", nullable=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("summary", sa.String(600), nullable=False),
        sa.Column("card", sa.JSON(), nullable=False),
        sa.Column("tool_call", sa.JSON(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("undo", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        *_stamps(created=False),
    )


def downgrade() -> None:
    for name in reversed(_TABLES):
        op.drop_table(name)
