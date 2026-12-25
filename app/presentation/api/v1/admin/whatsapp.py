"""Admin: WhatsApp bot switch, chats, staff replies."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select

from app.application.catalog.admin_list import paginate
from app.application.whatsapp.common import (
    bot_may_answer,
    digits,
    get_bot_settings,
    utcnow,
    window_open,
)
from app.application.whatsapp.replies import deliver, spent_today
from app.core.deps import AppSettings, DbSession
from app.infrastructure.persistence.models import WhatsAppConversation, WhatsAppMessage
from app.infrastructure.whatsapp.client import CloudApiSender, WhatsAppSender
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.admin_common import Paginated
from app.presentation.schemas.admin_whatsapp import (
    BotSettingsWrite,
    BotStatusOut,
    ChatMessageOut,
    ConversationDetailOut,
    ConversationOut,
    ConversationStatusIn,
    StaffReplyIn,
)

router = APIRouter(prefix="/admin/whatsapp", tags=["admin-whatsapp"])


def get_sender(settings: AppSettings) -> WhatsAppSender:
    return CloudApiSender(settings)


async def _get_or_404(
    db: DbSession, conv_id: int, *, lock: bool = False
) -> WhatsAppConversation:
    stmt = select(WhatsAppConversation).where(WhatsAppConversation.id == conv_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise HTTPException(404, detail="Không tìm thấy hội thoại.")
    return row


def _out(conv: WhatsAppConversation, preview: str = "") -> ConversationOut:
    item = ConversationOut.model_validate(conv)
    item.can_reply = window_open(conv)
    item.preview = preview
    return item


async def _bot_status(db: DbSession, settings: AppSettings) -> BotStatusOut:
    bot = await get_bot_settings(db)
    return BotStatusOut(
        mode=bot.mode,
        test_numbers=bot.test_numbers,
        whatsapp_ready=settings.whatsapp_enabled,
        model_ready=bool(settings.openrouter_api_key.strip()),
        model=settings.openrouter_model,
        spent_today_usd=await spent_today(db, settings),
        daily_budget_usd=settings.whatsapp_bot_daily_budget_usd,
    )


@router.get("/settings", response_model=BotStatusOut)
async def read_settings(db: DbSession, settings: AppSettings, _: AdminUser) -> BotStatusOut:
    return await _bot_status(db, settings)


@router.put("/settings", response_model=BotStatusOut)
async def update_settings(
    body: BotSettingsWrite, db: DbSession, settings: AppSettings, _: AdminUser, __: SameOrigin
) -> BotStatusOut:
    if body.mode != "off" and not (
        settings.whatsapp_enabled and settings.openrouter_api_key.strip()
    ):
        raise HTTPException(409, detail="Chưa cấu hình đủ khóa WhatsApp và OpenRouter.")
    if body.mode == "test" and not digits(body.test_numbers):
        raise HTTPException(422, detail="Nhập ít nhất một số để chạy thử.")
    bot = await get_bot_settings(db)
    bot.mode = body.mode
    bot.test_numbers = body.test_numbers.strip()
    await db.commit()
    return await _bot_status(db, settings)


@router.get("/conversations", response_model=Paginated[ConversationOut])
async def list_conversations(
    db: DbSession,
    _: AdminUser,
    page: int = 1,
    page_size: int = 25,
    q: str | None = None,
    status: Literal["bot", "human"] | None = None,
) -> Paginated[ConversationOut]:
    stmt = select(WhatsAppConversation).order_by(
        WhatsAppConversation.last_message_at.desc(), WhatsAppConversation.id.desc()
    )
    if status:
        stmt = stmt.where(WhatsAppConversation.status == status)
    if q and q.strip():
        clauses = [WhatsAppConversation.profile_name.contains(q.strip(), autoescape=True)]
        if digits(q):
            clauses.append(WhatsAppConversation.wa_id.contains(digits(q).lstrip("0")))
        stmt = stmt.where(or_(*clauses))
    items, total = await paginate(db, stmt, page=page, page_size=page_size)
    last_ids = (
        select(func.max(WhatsAppMessage.id))
        .where(WhatsAppMessage.conversation_id.in_([c.id for c in items]))
        .group_by(WhatsAppMessage.conversation_id)
    )
    last = await db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.id.in_(last_ids)))
    previews = {m.conversation_id: (m.body or f"[{m.type}]")[:120] for m in last}
    return Paginated(
        items=[_out(c, previews.get(c.id, "")) for c in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/conversations/{conv_id}", response_model=ConversationDetailOut)
async def read_conversation(conv_id: int, db: DbSession, _: AdminUser) -> ConversationDetailOut:
    conv = await _get_or_404(db, conv_id)
    rows = await db.scalars(
        select(WhatsAppMessage)
        .where(WhatsAppMessage.conversation_id == conv_id)
        .order_by(WhatsAppMessage.id.desc())
        .limit(200)
    )
    messages = [ChatMessageOut.model_validate(m) for m in reversed(rows.all())]
    return ConversationDetailOut(**_out(conv).model_dump(), messages=messages)


@router.post("/conversations/{conv_id}/reply", response_model=ChatMessageOut)
async def staff_reply(
    conv_id: int,
    body: StaffReplyIn,
    db: DbSession,
    _: AdminUser,
    __: SameOrigin,
    sender: Annotated[WhatsAppSender, Depends(get_sender)],
) -> WhatsAppMessage:
    conv = await _get_or_404(db, conv_id, lock=True)
    if not window_open(conv):
        raise HTTPException(
            409,
            detail="Khách nhắn lần cuối đã quá 24 giờ, WhatsApp không cho gửi tin tự do. "
            "Hãy gọi hoặc nhắn từ số khác.",
        )
    # The bot steps back before the message leaves, so both never answer.
    if conv.status != "human":
        conv.status = "human"
        conv.handoff_reason = "Nhân viên đã trả lời"
    conv.reply_due_at = None
    conv.unread_count = 0
    conv.last_message_at = utcnow()
    row = WhatsAppMessage(
        conversation_id=conv.id,
        sender="staff",
        type="text",
        body=body.body.strip(),
        status="sending",
    )
    db.add(row)
    await db.commit()
    await deliver(db, sender, conv, row)
    await db.refresh(row)
    return row


@router.put("/conversations/{conv_id}/status", response_model=ConversationOut)
async def set_status(
    conv_id: int,
    body: ConversationStatusIn,
    db: DbSession,
    _: AdminUser,
    __: SameOrigin,
) -> ConversationOut:
    conv = await _get_or_404(db, conv_id, lock=True)
    conv.status = body.status
    conv.unread_count = 0
    if body.status == "bot":
        conv.handoff_reason = None
        conv.staff_notified_at = None
        last = await db.scalar(
            select(WhatsAppMessage)
            .where(WhatsAppMessage.conversation_id == conv_id)
            .order_by(WhatsAppMessage.id.desc())
            .limit(1)
        )
        # The customer is still waiting: let the bot pick it up.
        if (
            last is not None
            and last.sender == "customer"
            and window_open(conv)
            and bot_may_answer(await get_bot_settings(db), conv)
        ):
            conv.reply_due_at = utcnow()
            conv.reply_attempts = 0
    else:
        conv.handoff_reason = "Nhân viên nhận hội thoại"
        conv.reply_due_at = None
    await db.commit()
    return _out(conv)
