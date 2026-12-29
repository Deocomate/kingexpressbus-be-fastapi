"""OpenRouter setup of the staff assistant: admin page first, environment second."""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import payment_expiry
from app.core.config import Settings
from app.infrastructure.persistence.models import AssistantMessage, AssistantSettings

DEFAULT_BUDGET_USD = Decimal("0.50")


def _cipher(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"assistant-openrouter-key:" + settings.jwt_secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_key(settings: Settings, key: str) -> str:
    return _cipher(settings).encrypt(key.encode()).decode()


def _saved_key(settings: Settings, row: AssistantSettings) -> str:
    if not row.api_key_encrypted:
        return ""
    try:
        return _cipher(settings).decrypt(row.api_key_encrypted.encode()).decode()
    except InvalidToken:  # JWT_SECRET was changed: the key has to be entered again
        return ""


async def get_row(db: AsyncSession) -> AssistantSettings:
    """The saved settings, or defaults that are only stored once somebody saves them.

    Reading must not insert: two requests at once would both try to.
    """
    return await db.get(AssistantSettings, 1, populate_existing=True) or AssistantSettings(
        id=1,
        api_key_encrypted="",
        model="",
        fallback_model="",
        daily_budget_usd=DEFAULT_BUDGET_USD,
        confirm_mode="smart",
    )


def key_source(settings: Settings, row: AssistantSettings) -> str:
    if _saved_key(settings, row):
        return "saved"
    return "env" if settings.openrouter_api_key.strip() else "none"


def key_hint(settings: Settings, row: AssistantSettings) -> str:
    """Last characters only, enough to tell two keys apart."""
    key = _saved_key(settings, row) or settings.openrouter_api_key.strip()
    return key[-4:] if len(key) >= 12 else ""


def model_settings(
    settings: Settings,
    row: AssistantSettings,
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> Settings:
    """Settings for the OpenRouter client; `api_key` / `model` try unsaved values."""
    chosen = (model or row.model).strip() or settings.openrouter_model
    # An own model without a fallback means none, not the one of the WhatsApp bot.
    own = bool(model or row.model.strip())
    fallback = row.fallback_model.strip() or ("" if own else settings.openrouter_fallback_models)
    if model or fallback == chosen:
        fallback = ""
    return settings.model_copy(
        update={
            "openrouter_api_key": (api_key or "").strip()
            or _saved_key(settings, row)
            or settings.openrouter_api_key,
            "openrouter_model": chosen,
            "openrouter_fallback_models": fallback,
            # Reasoning counts too; at 900 an answer was cut off in the middle of a call.
            "openrouter_max_tokens": 3000,
            "openrouter_timeout_seconds": 40,
        }
    )


async def spent_today(db: AsyncSession, settings: Settings) -> float:
    tz = payment_expiry._app_tz(settings)
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    start_utc = start.astimezone(timezone.utc).replace(tzinfo=None)
    return float(
        await db.scalar(
            select(func.coalesce(func.sum(AssistantMessage.cost_usd), 0)).where(
                AssistantMessage.created_at >= start_utc,
                AssistantMessage.created_at < start_utc + timedelta(days=2),
            )
        )
        or 0
    )
