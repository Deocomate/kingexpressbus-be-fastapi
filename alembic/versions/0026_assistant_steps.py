"""Steps and duration of each assistant answer.

Revision ID: 0026_assistant_steps
Revises: 0025_staff_assistant
"""

import sqlalchemy as sa
from alembic import op

revision = "0026_assistant_steps"
down_revision = "0025_staff_assistant"
branch_labels = None
depends_on = None

_TABLE = "assistant_messages"


def upgrade() -> None:
    # A new database already has the columns: the baseline creates all models.
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    for column in (
        sa.Column("steps", sa.JSON(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
    ):
        if column.name not in existing:
            op.add_column(_TABLE, column)


def downgrade() -> None:
    op.drop_column(_TABLE, "duration_ms")
    op.drop_column(_TABLE, "steps")
