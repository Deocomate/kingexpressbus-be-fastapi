"""Second WhatsApp number of the website, with its own on/off switch.

Revision ID: 0021_second_whatsapp
Revises: 0020_whatsapp_bot

The company asked for this number on 2026-12-25; it starts switched on and
staff turn it off in the admin when the first number is enough.
"""

import sqlalchemy as sa
from alembic import op

revision = "0021_second_whatsapp"
down_revision = "0020_whatsapp_bot"
branch_labels = None
depends_on = None

_TABLE = "web_profiles"
_COLUMNS = (
    ("whatsapp_2", sa.String(64), {"nullable": True}),
    ("whatsapp_2_enabled", sa.Boolean(), {"nullable": False, "server_default": sa.false()}),
)
NUMBER = "+84924300366"


def _existing_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # A new database already has the columns: the baseline creates all models.
    existing = _existing_columns()
    for name, type_, options in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, **options))
    op.get_bind().execute(
        sa.text(
            "UPDATE web_profiles SET whatsapp_2 = :number, whatsapp_2_enabled = 1 "
            "WHERE is_default = 1 AND whatsapp_2 IS NULL"
        ),
        {"number": NUMBER},
    )


def downgrade() -> None:
    existing = _existing_columns()
    for name, _type, _options in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
