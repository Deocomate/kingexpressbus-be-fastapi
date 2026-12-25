"""Admin schemas: WhatsApp bot."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

# Stored as naive UTC; the browser needs the offset to show local time.
Utc = Annotated[datetime, AfterValidator(lambda v: v.replace(tzinfo=timezone.utc))]


class BotStatusOut(BaseModel):
    mode: Literal["off", "test", "on"]
    test_numbers: str
    whatsapp_ready: bool
    model_ready: bool
    model: str
    spent_today_usd: float
    daily_budget_usd: float


class BotSettingsWrite(BaseModel):
    mode: Literal["off", "test", "on"]
    test_numbers: str = Field(default="", max_length=2000)


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    wa_id: str | None
    profile_name: str | None
    status: Literal["bot", "human"]
    handoff_reason: str | None
    unread_count: int
    last_message_at: Utc | None
    can_reply: bool = False
    preview: str = ""


class ChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sender: Literal["customer", "bot", "staff"]
    type: str
    body: str
    status: str
    error: str | None
    created_at: Utc


class ConversationDetailOut(ConversationOut):
    messages: list[ChatMessageOut]


class StaffReplyIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class ConversationStatusIn(BaseModel):
    status: Literal["bot", "human"]
