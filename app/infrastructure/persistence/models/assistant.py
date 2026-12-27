"""Staff assistant: OpenRouter setup, chat sessions and the log of what it changed."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.mysql import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base, TimestampMixin


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


class AssistantSettings(Base, TimestampMixin):
    """Single row (id=1), edited from the admin page."""

    __tablename__ = "assistant_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # Encrypted with a key derived from JWT_SECRET. Empty = OPENROUTER_API_KEY.
    api_key_encrypted: Mapped[str] = mapped_column(Text, default="")
    # Empty = OPENROUTER_MODEL / OPENROUTER_FALLBACK_MODELS.
    model: Mapped[str] = mapped_column(String(160), default="")
    fallback_model: Mapped[str] = mapped_column(String(160), default="")
    daily_budget_usd: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=Decimal("0.50"))
    # smart = ask before price changes and large closures, always, never.
    confirm_mode: Mapped[str] = mapped_column(String(8), default="smart")


class AssistantSession(Base, TimestampMixin):
    __tablename__ = "assistant_sessions"
    __table_args__ = (Index("ix_assistant_sessions_user", "user_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE")
    )
    turns: Mapped[int] = mapped_column(Integer, default=0)
    last_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class AssistantMessage(Base, TimestampMixin):
    __tablename__ = "assistant_messages"
    __table_args__ = (Index("ix_assistant_messages_session", "session_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assistant_sessions.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    body: Mapped[str] = mapped_column(Text, default="")
    is_error: Mapped[bool] = mapped_column(Boolean, default=False)
    # Look-up results, drawn by the page: [{title, rows: [{label, value}], more}]
    tables: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    # What it did to get there, see application/assistant/trace.py.
    steps: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    # NULL while the answer is being worked on.
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str] = mapped_column(String(160), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    # Counted against the daily budget: always UTC, whatever MySQL's time zone.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class AssistantAction(Base, TimestampMixin):
    """One change, planned in full before it is applied so it can be shown and undone."""

    __tablename__ = "assistant_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("assistant_messages.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(24))
    # pending | applied | cancelled | replaced | undone
    status: Mapped[str] = mapped_column(String(16), default="pending")
    summary: Mapped[str] = mapped_column(String(600), default="")
    card: Mapped[Any] = mapped_column(JSON)
    # What the model asked for, replayed to it as history: {name, arguments}
    tool_call: Mapped[Any] = mapped_column(JSON)
    # Exact ids, dates and prices to write.
    payload: Mapped[Any] = mapped_column(JSON)
    undo: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
