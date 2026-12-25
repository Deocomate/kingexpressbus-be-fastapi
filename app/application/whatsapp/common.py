"""Shared helpers of the WhatsApp bot."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.persistence.models import WhatsAppConversation, WhatsAppSettings

SERVICE_WINDOW = timedelta(hours=24)
_VIETNAMESE = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.I)


def utcnow() -> datetime:
    # MySQL DATETIME has no fraction and would round .5s up into the future.
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def looks_vietnamese(text: str) -> bool:
    return bool(_VIETNAMESE.search(text))


async def get_bot_settings(db: AsyncSession) -> WhatsAppSettings:
    row = await db.get(WhatsAppSettings, 1, populate_existing=True)
    if row is None:
        row = WhatsAppSettings(id=1, mode="off", test_numbers="")
        db.add(row)
        await db.flush()
    return row


def bot_may_answer(bot: WhatsAppSettings, conv: WhatsAppConversation) -> bool:
    if conv.status != "bot":
        return False
    if bot.mode == "on":
        return True
    if bot.mode == "test" and conv.wa_id:
        allowed = {digits(n) for n in re.split(r"[,;\n]", bot.test_numbers)}
        return conv.wa_id in allowed
    return False


def window_open(conv: WhatsAppConversation, now: datetime | None = None) -> bool:
    """Meta accepts free-form messages for 24h after the customer's last one."""
    if conv.last_customer_at is None:
        return False
    return (now or utcnow()) - conv.last_customer_at < SERVICE_WINDOW
