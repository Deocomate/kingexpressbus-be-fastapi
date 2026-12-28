"""Admin schemas: staff assistant and its OpenRouter setup."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

ConfirmMode = Literal["smart", "always", "never"]


class AssistantSettingsOut(BaseModel):
    # saved = entered here, env = OPENROUTER_API_KEY, none = missing.
    key_source: Literal["saved", "env", "none"]
    key_hint: str
    model: str
    default_model: str
    fallback_model: str
    daily_budget_usd: float
    spent_today_usd: float
    confirm_mode: ConfirmMode


class AssistantSettingsWrite(BaseModel):
    # None = keep the saved key, "" = remove it.
    api_key: str | None = Field(default=None, max_length=300)
    model: str = Field(default="", max_length=160)
    fallback_model: str = Field(default="", max_length=160)
    daily_budget_usd: float = Field(ge=0.01, le=100)
    confirm_mode: ConfirmMode = "smart"


class ModelTestIn(BaseModel):
    api_key: str | None = Field(default=None, max_length=300)
    model: str = Field(default="", max_length=160)


class ModelTestOut(BaseModel):
    ok: bool
    message: str
    model: str = ""
    seconds: float = 0
    cost_usd: float = 0


class ModelOut(BaseModel):
    id: str
    name: str
    input_usd: float  # per 1M tokens
    output_usd: float


class ActionOut(BaseModel):
    id: int
    kind: str
    status: Literal["pending", "expired", "applied", "cancelled", "replaced", "undone"]
    summary: str
    card: dict[str, Any]
    created_at: datetime
    user_name: str | None = None
    # The ticket it issued, while that ticket is still there.
    booking_id: int | None = None


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    body: str
    is_error: bool
    tables: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[ActionOut] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    duration_ms: int | None = None
    running: bool = False
    created_at: datetime


class ChatOut(BaseModel):
    session_id: int | None
    messages: list[MessageOut]
    turns_left: int
    tokens: int
    cost_usd: float
    ready: bool


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    new_session: bool = False
