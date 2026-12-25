"""Online / offline / hidden status for each WhatsApp number of the website.

Revision ID: 0022_whatsapp_status
Revises: 0021_second_whatsapp

Replaces the on/off switch of the second number. "Off" becomes offline, not
hidden: the company wants both numbers visible so that customers who already
chat with the old one still find it. ``whatsapp_2_enabled`` is no longer read;
the column stays because the previous version still runs during the deploy.
"""

import sqlalchemy as sa
from alembic import op

revision = "0022_whatsapp_status"
down_revision = "0021_second_whatsapp"
branch_labels = None
depends_on = None

_TABLE = "web_profiles"
_COLUMNS = ("whatsapp_status", "whatsapp_2_status")


def _existing_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # A new database already has the columns: the baseline creates all models.
    existing = _existing_columns()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(
                _TABLE,
                sa.Column(name, sa.String(16), nullable=False, server_default="online"),
            )
    op.get_bind().execute(
        sa.text(
            "UPDATE web_profiles SET whatsapp_2_status = 'offline' WHERE whatsapp_2_enabled = 0"
        )
    )


def downgrade() -> None:
    existing = _existing_columns()
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
