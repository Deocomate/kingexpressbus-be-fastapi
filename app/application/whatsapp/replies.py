"""Worker side of the bot: answer due conversations, hand over, tell staff.

A conversation is claimed with a time-limited lock, so a crashed worker only
delays the answer. The outgoing message is stored before it is sent and never
sent twice: when the outcome is unknown, staff take over.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.booking import payment_expiry
from app.application.whatsapp import agent
from app.application.whatsapp.common import (
    bot_may_answer,
    get_bot_settings,
    looks_vietnamese,
    utcnow,
)
from app.core.config import Settings
from app.infrastructure.llm.openrouter import ChatModel, LlmError
from app.infrastructure.mail import mail_queue
from app.infrastructure.persistence.models import (
    WebProfile,
    WhatsAppAiRun,
    WhatsAppConversation,
    WhatsAppMessage,
)
from app.infrastructure.whatsapp.client import WhatsAppSender, WhatsAppSendError

logger = logging.getLogger(__name__)

LOCK = timedelta(minutes=5)
HISTORY = 24
MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(seconds=20)
STAFF_REMINDER_EVERY = timedelta(minutes=30)
# Types the bot can read; anything else (photo, voice, location...) needs a person.
_READABLE = {"text", "button", "interactive"}
_SILENT = {"reaction", "sticker", "system", "edit", "revoke"}

_COLLEAGUE = {
    "en": "Thank you for your message. A colleague from King Express Bus will reply to you "
    "here as soon as possible.",
    "vi": "Cảm ơn bạn đã nhắn tin. Nhân viên King Express Bus sẽ trả lời bạn tại đây sớm "
    "nhất có thể ạ.",
}
_GOT_FILE = {
    "en": "Thank you, we have your file. A colleague from King Express Bus will check it and "
    "reply to you here as soon as possible.",
    "vi": "Cảm ơn bạn, nhà xe đã nhận được tệp bạn gửi. Nhân viên sẽ kiểm tra và trả lời bạn "
    "tại đây sớm nhất có thể ạ.",
}


@dataclass
class _Outgoing:
    row: WhatsAppMessage
    image_url: str | None = None


async def _claim(db: AsyncSession) -> int | None:
    now = utcnow()
    conv = await db.scalar(
        select(WhatsAppConversation)
        .where(
            WhatsAppConversation.reply_due_at <= now,
            or_(
                WhatsAppConversation.locked_until.is_(None),
                WhatsAppConversation.locked_until < now,
            ),
        )
        .order_by(WhatsAppConversation.reply_due_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if conv is None:
        return None
    conv.locked_until = now + LOCK
    await db.commit()
    return int(conv.id)


async def _lock(db: AsyncSession, conv_id: int) -> WhatsAppConversation:
    # End the read snapshot first, so what follows sees the newest messages.
    await db.commit()
    return (
        await db.execute(
            select(WhatsAppConversation)
            .where(WhatsAppConversation.id == conv_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


def _finish(conv: WhatsAppConversation) -> None:
    conv.reply_due_at = None
    conv.locked_until = None
    conv.reply_attempts = 0


async def _recent(db: AsyncSession, conv_id: int) -> list[WhatsAppMessage]:
    rows = await db.scalars(
        select(WhatsAppMessage)
        .where(WhatsAppMessage.conversation_id == conv_id)
        .order_by(WhatsAppMessage.id.desc())
        .limit(HISTORY)
        .execution_options(populate_existing=True)
    )
    return list(reversed(rows.all()))


def _day_start(settings: Settings) -> datetime:
    local = datetime.now(payment_expiry._app_tz(settings))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).replace(tzinfo=None)


async def spent_today(db: AsyncSession, settings: Settings) -> float:
    return float(
        await db.scalar(
            select(func.coalesce(func.sum(WhatsAppAiRun.cost_usd), 0)).where(
                WhatsAppAiRun.run_at >= _day_start(settings)
            )
        )
    )


async def _over_limit(db: AsyncSession, conv_id: int, settings: Settings) -> str | None:
    if await spent_today(db, settings) >= settings.whatsapp_bot_daily_budget_usd:
        return "Bot đã dùng hết ngân sách hôm nay"
    runs = await db.scalar(
        select(func.count(WhatsAppAiRun.id)).where(
            WhatsAppAiRun.conversation_id == conv_id,
            WhatsAppAiRun.run_at >= _day_start(settings),
        )
    )
    if int(runs or 0) >= settings.whatsapp_bot_max_replies_per_day:
        return "Khách nhắn quá nhiều trong ngày"
    return None


async def _notify_staff(
    db: AsyncSession, conv: WhatsAppConversation, last_text: str, settings: Settings
) -> None:
    """Email the office. Commits (the mail queue does)."""
    profile_email = await db.scalar(
        select(WebProfile.email).where(WebProfile.is_default.is_(True)).limit(1)
    )
    to = (settings.admin_notify_email or profile_email or settings.mail_from or "").strip()
    conv.staff_notified_at = utcnow()
    if not to:
        logger.warning("WhatsApp handover: no staff email configured")
        await db.commit()
        return
    who = conv.profile_name or "Khách"
    phone = f"+{conv.wa_id}" if conv.wa_id else "số điện thoại bị ẩn"
    link = f"{settings.frontend_base_url.rstrip('/')}/quan-tri/whatsapp?c={conv.id}"
    lines = [
        f"<p><b>{html.escape(who)}</b> ({html.escape(phone)}) đang chờ nhân viên trả lời.</p>",
        f"<p>Lý do: {html.escape(conv.handoff_reason or '')}</p>",
        f"<p>Tin gần nhất: {html.escape(last_text[:500])}</p>",
        f'<p><a href="{html.escape(link)}">Mở hội thoại</a></p>',
    ]
    await mail_queue.enqueue_mail_job(
        db,
        to=[to],
        subject=f"[WhatsApp] {who} cần nhân viên".replace("\n", " "),
        html="".join(lines),
        kind="whatsapp_handoff",
    )


async def deliver(
    db: AsyncSession,
    sender: WhatsAppSender,
    conv: WhatsAppConversation,
    row: WhatsAppMessage,
    image_url: str | None = None,
) -> bool:
    """Send one stored message and record the outcome (commits)."""
    message_id, error = None, None
    try:
        if image_url:
            message_id = await sender.send_image(
                wa_id=conv.wa_id, user_id=conv.user_id, url=image_url, caption=row.body
            )
        else:
            message_id = await sender.send_text(
                wa_id=conv.wa_id, user_id=conv.user_id, body=row.body
            )
    except WhatsAppSendError as exc:
        error = str(exc)[:500]
        logger.error("WhatsApp send failed for conversation %s: %s", conv.id, error)
    row.wa_message_id = message_id
    row.status = "failed" if error else "sent"
    row.error = error
    await db.commit()
    return error is None


async def _commit_answer(
    db: AsyncSession,
    conv_id: int,
    seen_id: int,
    *,
    text: str,
    images: list[tuple[str, str]],
    handoff_reason: str | None,
) -> tuple[WhatsAppConversation, list[_Outgoing]] | None:
    """Store the answer unless the chat moved on while it was being written."""
    conv = await _lock(db, conv_id)
    if not bot_may_answer(await get_bot_settings(db), conv):
        _finish(conv)
        await db.commit()
        return None
    newest = await db.scalar(
        select(func.max(WhatsAppMessage.id)).where(
            WhatsAppMessage.conversation_id == conv_id,
            WhatsAppMessage.type.not_in(_SILENT),
        )
    )
    if int(newest or 0) > seen_id:
        # The webhook already set a new reply_due_at: answer everything at once.
        conv.locked_until = None
        await db.commit()
        return None
    now = utcnow()
    out = [_Outgoing(WhatsAppMessage(conversation_id=conv_id, sender="bot", type="text", body=text))]
    for url, caption in images:
        row = WhatsAppMessage(conversation_id=conv_id, sender="bot", type="image", body=caption)
        out.append(_Outgoing(row, url))
    for item in out:
        item.row.status = "sending"
        db.add(item.row)
        await db.flush()
    _finish(conv)
    conv.last_message_at = now
    if handoff_reason:
        conv.status = "human"
        conv.handoff_reason = handoff_reason[:500]
    else:
        conv.unread_count = 0
    await db.commit()
    return conv, out


async def _process(
    db: AsyncSession, conv_id: int, settings: Settings, model: ChatModel, sender: WhatsAppSender
) -> None:
    conv = await _lock(db, conv_id)
    rows = await _recent(db, conv_id)
    waiting: list[WhatsAppMessage] = []
    for row in reversed(rows):
        if row.sender != "customer":
            break
        if row.type not in _SILENT:
            waiting.insert(0, row)
    if not waiting:
        _finish(conv)
        await db.commit()
        return
    last_text = waiting[-1].body or f"[{waiting[-1].type}]"

    if conv.status == "human":
        _finish(conv)
        last = conv.staff_notified_at
        if last is None or utcnow() - last >= STAFF_REMINDER_EVERY:
            await _notify_staff(db, conv, last_text, settings)
        else:
            await db.commit()
        return
    if not bot_may_answer(await get_bot_settings(db), conv):
        _finish(conv)
        await db.commit()
        return

    seen_id = max(r.id for r in rows)
    attempts = conv.reply_attempts
    wa_id = conv.wa_id
    limit = await _over_limit(db, conv_id, settings)
    await db.commit()  # no row lock while the model is thinking

    customer_text = " ".join(r.body for r in rows if r.sender == "customer")
    lang = "vi" if looks_vietnamese(customer_text) else "en"
    text, images, reason = _COLLEAGUE[lang], [], limit
    if not limit and any(r.type not in _READABLE for r in waiting):
        text, reason = _GOT_FILE[lang], "Khách gửi ảnh, tệp hoặc ghi âm (có thể là biên lai)"
    elif not limit:
        run = WhatsAppAiRun(
            conversation_id=conv_id, run_at=utcnow(), model="", cost_usd=0, outcome="started"
        )
        db.add(run)
        await db.commit()
        usage = agent.Usage()
        error: LlmError | None = None
        try:
            result = await agent.answer(
                db, settings, model, wa_id=wa_id, rows=rows, usage=usage
            )
        except LlmError as exc:
            error = exc
            logger.warning("WhatsApp bot model error: %s", exc)
        run.model, run.cost_usd = usage.model, round(usage.cost_usd, 6)
        if error is not None:
            run.outcome = "error"
            if error.retryable and attempts + 1 < MAX_ATTEMPTS:
                conv = await _lock(db, conv_id)
                conv.reply_attempts = attempts + 1
                conv.reply_due_at = utcnow() + RETRY_DELAY * (attempts + 1)
                conv.locked_until = None
                await db.commit()
                return
            reason = "Bot không gọi được mô hình AI"
        elif result.failure:
            run.outcome = "rejected"
            reason = result.handoff_reason or result.failure
        else:
            run.outcome = "handoff" if result.handoff_reason else "answered"
            text, images, reason = result.text, result.images, result.handoff_reason

    stored = await _commit_answer(
        db, conv_id, seen_id, text=text, images=images, handoff_reason=reason
    )
    if stored is None:
        return
    conv, outgoing = stored
    for item in outgoing:
        if not await deliver(db, sender, conv, item.row, item.image_url):
            reason = reason or "Bot gửi tin không thành công"
            conv = await _lock(db, conv_id)
            conv.status = "human"
            conv.handoff_reason = reason
            conv.unread_count = max(conv.unread_count, 1)
            break
    if reason:
        await _notify_staff(db, conv, last_text, settings)


async def process_one(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    model: ChatModel,
    sender: WhatsAppSender,
) -> bool:
    """Handle one due conversation. False when there is none."""
    async with sessions() as db:
        conv_id = await _claim(db)
    if conv_id is None:
        return False
    try:
        async with sessions() as db:
            await _process(db, conv_id, settings, model, sender)
    except Exception:
        # Never lose a customer to a bug: a person takes over.
        logger.exception("WhatsApp bot failed on conversation %s", conv_id)
        async with sessions() as db:
            conv = await _lock(db, conv_id)
            _finish(conv)
            conv.status = "human"
            conv.handoff_reason = "Bot gặp lỗi khi xử lý tin nhắn"
            await _notify_staff(db, conv, "", settings)
    return True
