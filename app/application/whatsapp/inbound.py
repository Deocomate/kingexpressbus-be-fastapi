"""Store what Meta's webhook delivers and queue conversations for an answer.

Nothing slow happens here: Meta expects a quick 200 and redelivers otherwise,
so the worker (see replies.py) does the thinking and sending.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.whatsapp.common import bot_may_answer, digits, get_bot_settings, utcnow
from app.core.config import Settings
from app.infrastructure.persistence.models import WhatsAppConversation, WhatsAppMessage

logger = logging.getLogger(__name__)

# Stored for staff, but not something to answer.
_SILENT_TYPES = {"reaction", "sticker", "system", "edit", "revoke"}
# A redelivery this old would make the bot answer out of the blue.
_STALE_AFTER = timedelta(minutes=30)
_STATUS_ORDER = {"sending": 0, "sent": 1, "delivered": 2, "read": 3}


def _list(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def message_text(message: dict[str, Any]) -> str:
    kind = message.get("type")
    part = _dict(message.get(str(kind)))
    if kind == "text":
        text = part.get("body")
    elif kind == "button":
        text = part.get("text")
    elif kind == "interactive":
        reply = _dict(part.get("button_reply")) or _dict(part.get("list_reply"))
        text = reply.get("title")
    elif kind == "reaction":
        text = part.get("emoji")
    else:
        text = part.get("caption")
    return str(text or "")[:4000]


def _sent_at(message: dict[str, Any]) -> datetime:
    try:
        sent = datetime.fromtimestamp(int(message["timestamp"]), timezone.utc)
        return min(sent.replace(tzinfo=None), utcnow())
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return utcnow()


async def _locked(db: AsyncSession, clause: Any) -> WhatsAppConversation | None:
    return await db.scalar(
        select(WhatsAppConversation)
        .where(clause)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _find(
    db: AsyncSession, wa_id: str | None, user_id: str | None
) -> WhatsAppConversation | None:
    if user_id:
        conv = await _locked(db, WhatsAppConversation.user_id == user_id)
        if conv is not None:
            if wa_id and conv.wa_id != wa_id:
                other = await _locked(db, WhatsAppConversation.wa_id == wa_id)
                if other is not None:
                    other.wa_id = None
                    await db.flush()
                conv.wa_id = wa_id
            return conv
    if wa_id:
        conv = await _locked(db, WhatsAppConversation.wa_id == wa_id)
        if conv is not None and user_id and conv.user_id:
            # Same number, another WhatsApp user: the number changed hands.
            # The new owner must not inherit the old chat.
            conv.wa_id = None
            await db.flush()
            return None
        if conv is not None and user_id:
            conv.user_id = user_id
        return conv
    return None


async def _get_or_create(
    db: AsyncSession, wa_id: str | None, user_id: str | None, name: str | None
) -> WhatsAppConversation:
    conv = await _find(db, wa_id, user_id)
    if conv is None:
        try:
            async with db.begin_nested():
                conv = WhatsAppConversation(wa_id=wa_id, user_id=user_id, status="bot")
                db.add(conv)
        except IntegrityError:
            conv = await _find(db, wa_id, user_id)
            if conv is None:
                raise
    if name:
        conv.profile_name = name[:255]
    return conv


async def _store(
    db: AsyncSession, conv: WhatsAppConversation, **values: Any
) -> WhatsAppMessage | None:
    """Insert once per WhatsApp message id; None when it is a redelivery."""
    try:
        async with db.begin_nested():
            row = WhatsAppMessage(conversation_id=conv.id, **values)
            db.add(row)
        return row
    except IntegrityError:
        return None


async def _on_customer_message(
    db: AsyncSession, value: dict[str, Any], message: dict[str, Any], settings: Settings
) -> None:
    message_id = str(message.get("id") or "")
    wa_id = digits(message.get("from")) or None
    user_id = str(message.get("from_user_id") or "") or None
    if not message_id or not (wa_id or user_id):
        return
    # Group messages carry group_id; the bot only talks one to one.
    if message.get("group_id"):
        return
    name = None
    for contact in _list(value.get("contacts")):
        if (user_id and contact.get("user_id") == user_id) or (
            wa_id and digits(contact.get("wa_id")) == wa_id
        ):
            name = _dict(contact.get("profile")).get("name")
    conv = await _get_or_create(db, wa_id, user_id, str(name) if name else None)
    kind = str(message.get("type") or "unknown")[:32]
    stored = await _store(
        db,
        conv,
        wa_message_id=message_id,
        sender="customer",
        type=kind,
        body=message_text(message),
        status="received",
    )
    if stored is None:
        return
    now = utcnow()
    sent_at = _sent_at(message)
    conv.last_message_at = now
    conv.last_customer_at = max(sent_at, conv.last_customer_at or sent_at)
    conv.unread_count = (conv.unread_count or 0) + 1
    if kind in _SILENT_TYPES:
        return
    # In human mode the worker only reminds staff (see replies.py).
    may_answer = bot_may_answer(await get_bot_settings(db), conv)
    if (may_answer or conv.status == "human") and now - sent_at < _STALE_AFTER:
        conv.reply_due_at = now + timedelta(seconds=settings.whatsapp_bot_reply_delay_seconds)
        conv.reply_attempts = 0


async def _on_staff_echo(db: AsyncSession, echo: dict[str, Any]) -> None:
    """Staff answered from the WhatsApp Business app: the bot steps back.

    Only sent for numbers shared between the app and the API (coexistence).
    """
    message_id = str(echo.get("id") or "")
    wa_id = digits(echo.get("to")) or None
    user_id = str(echo.get("to_user_id") or "") or None
    if not message_id or not (wa_id or user_id):
        return
    conv = await _get_or_create(db, wa_id, user_id, None)
    stored = await _store(
        db,
        conv,
        wa_message_id=message_id,
        sender="staff",
        type=str(echo.get("type") or "unknown")[:32],
        body=message_text(echo),
        status="sent",
    )
    if stored is None:
        return
    if conv.status != "human":
        conv.status = "human"
        conv.handoff_reason = "Nhân viên đã trả lời trên ứng dụng WhatsApp"
    conv.reply_due_at = None
    conv.unread_count = 0
    conv.last_message_at = utcnow()


async def _on_status(db: AsyncSession, status: dict[str, Any]) -> None:
    row = await db.scalar(
        select(WhatsAppMessage)
        .where(WhatsAppMessage.wa_message_id == str(status.get("id") or ""))
        .with_for_update()
    )
    if row is None or row.sender == "customer":
        return
    new = str(status.get("status") or "")
    if new == "failed":
        error = (_list(status.get("errors")) or [{}])[0]
        row.status = "failed"
        row.error = f"#{error.get('code')}: {error.get('title') or error.get('message')}"[:500]
    elif _STATUS_ORDER.get(new, -1) > _STATUS_ORDER.get(row.status, 99):
        row.status = new


async def handle_webhook(db: AsyncSession, payload: dict[str, Any], settings: Settings) -> None:
    """Commit message by message so a batch never holds locks for long."""
    ours = settings.whatsapp_phone_number_id.strip()
    for entry in _list(payload.get("entry")):
        for change in _list(entry.get("changes")):
            value = _dict(change.get("value"))
            if str(_dict(value.get("metadata")).get("phone_number_id")) != ours:
                continue
            if change.get("field") == "messages":
                for message in _list(value.get("messages")):
                    await _on_customer_message(db, value, message, settings)
                    await db.commit()
                for status in _list(value.get("statuses")):
                    await _on_status(db, status)
                    await db.commit()
            elif change.get("field") == "smb_message_echoes":
                for echo in _list(value.get("message_echoes")):
                    await _on_staff_echo(db, echo)
                    await db.commit()
