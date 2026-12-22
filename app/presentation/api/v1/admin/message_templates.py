"""Admin CRUD: reusable message templates."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, or_, select

from app.application.catalog.admin_list import paginate
from app.application.catalog.reorder import reorder_full_table
from app.core.deps import DbSession
from app.infrastructure.persistence.models import MessageTemplate
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.admin_common import MessageOut, Paginated, ReorderRequest
from app.presentation.schemas.admin_message_templates import (
    MessageTemplateOut,
    MessageTemplateWrite,
)

router = APIRouter(prefix="/admin/message-templates", tags=["admin-message-templates"])


async def _get_or_404(db: DbSession, item_id: int) -> MessageTemplate:
    row = await db.get(MessageTemplate, item_id)
    if row is None:
        raise HTTPException(404, detail="Không tìm thấy mẫu tin nhắn.")
    return row


@router.get("", response_model=Paginated[MessageTemplateOut])
async def list_message_templates(
    db: DbSession, _: AdminUser, page: int = 1, page_size: int = 25, q: str | None = None
) -> Paginated[MessageTemplateOut]:
    stmt = select(MessageTemplate).order_by(
        MessageTemplate.priority.desc(), MessageTemplate.id.desc()
    )
    if q:
        stmt = stmt.where(
            or_(
                MessageTemplate.title.contains(q, autoescape=True),
                MessageTemplate.content.contains(q, autoescape=True),
            )
        )
    items, total = await paginate(db, stmt, page=page, page_size=page_size)
    return Paginated(
        items=[MessageTemplateOut.model_validate(i) for i in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=MessageTemplateOut, status_code=201)
async def create_message_template(
    body: MessageTemplateWrite, db: DbSession, _: AdminUser, __: SameOrigin
) -> MessageTemplate:
    max_priority = await db.scalar(select(func.max(MessageTemplate.priority)))
    row = MessageTemplate(**body.model_dump(), priority=(max_priority or 0) + 1)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@router.put("/{item_id}", response_model=MessageTemplateOut)
async def update_message_template(
    item_id: int, body: MessageTemplateWrite, db: DbSession, _: AdminUser, __: SameOrigin
) -> MessageTemplate:
    row = await _get_or_404(db, item_id)
    row.title = body.title
    row.content = body.content
    await db.commit()
    await db.refresh(row)
    return row


@router.delete("/{item_id}", response_model=MessageOut)
async def delete_message_template(
    item_id: int, db: DbSession, _: AdminUser, __: SameOrigin
) -> MessageOut:
    await db.delete(await _get_or_404(db, item_id))
    await db.commit()
    return MessageOut(message="Deleted")


@router.post("/reorder", response_model=MessageOut)
async def reorder_message_templates(
    body: ReorderRequest, db: DbSession, _: AdminUser, __: SameOrigin
) -> MessageOut:
    await reorder_full_table(db, MessageTemplate, body.ids)
    return MessageOut(message="Reordered")
