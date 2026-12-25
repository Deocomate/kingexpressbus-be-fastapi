"""WhatsApp bot: switch, conversations, messages and model usage."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base, TimestampMixin


class WhatsAppSettings(Base, TimestampMixin):
    """Single row (id=1): the global switch, changed from the admin page."""

    __tablename__ = "whatsapp_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # off = store messages only, test = answer `test_numbers` only, on = everyone.
    mode: Mapped[str] = mapped_column(String(8), default="off")
    test_numbers: Mapped[str] = mapped_column(Text, default="")


class WhatsAppConversation(Base, TimestampMixin):
    __tablename__ = "whatsapp_conversations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Digits only, no "+". NULL when the customer hides the number behind a username.
    wa_id: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    # Meta's business-scoped user id; present even when the number is not.
    user_id: Mapped[str | None] = mapped_column(
        String(160, collation="utf8mb4_bin"), unique=True, nullable=True
    )
    profile_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # bot = the bot answers, human = staff took over and the bot stays silent.
    status: Mapped[str] = mapped_column(String(8), default="bot")
    handoff_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    unread_count: Mapped[int] = mapped_column(Integer, default=0)
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    # Opens Meta's 24-hour window for free-form replies.
    last_customer_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    staff_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Work queue: the worker answers when reply_due_at has passed.
    reply_due_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reply_attempts: Mapped[int] = mapped_column(Integer, default=0)


class WhatsAppMessage(Base, TimestampMixin):
    __tablename__ = "whatsapp_messages"
    __table_args__ = (Index("ix_whatsapp_messages_conversation", "conversation_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("whatsapp_conversations.id", ondelete="CASCADE")
    )
    # Unique: Meta redelivers webhooks for up to 7 days.
    wa_message_id: Mapped[str | None] = mapped_column(
        String(191, collation="utf8mb4_bin"), unique=True, nullable=True
    )
    sender: Mapped[str] = mapped_column(String(16))  # customer | bot | staff
    type: Mapped[str] = mapped_column(String(32), default="text")
    body: Mapped[str] = mapped_column(Text, default="")
    # received | sending | sent | delivered | read | failed
    status: Mapped[str] = mapped_column(String(16), default="received")
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Shown to staff: always UTC, whatever time zone the MySQL server uses.
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0),
    )


class WhatsAppAiRun(Base, TimestampMixin):
    """One bot answer attempt, counted against the budget even if not sent."""

    __tablename__ = "whatsapp_ai_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("whatsapp_conversations.id", ondelete="CASCADE")
    )
    model: Mapped[str] = mapped_column(String(120), default="")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    outcome: Mapped[str] = mapped_column(String(32), default="")
    run_at: Mapped[datetime] = mapped_column(DateTime, index=True)
