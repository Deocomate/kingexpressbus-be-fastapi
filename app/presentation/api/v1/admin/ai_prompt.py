"""Admin: the prompt staff copy into an AI chat to answer customers."""

from __future__ import annotations

from fastapi import APIRouter

from app.application.ai_prompt.builder import build_prompt, get_house_rules
from app.core.deps import AppSettings, DbSession
from app.infrastructure.persistence.models import AiPromptSettings
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.admin_ai_prompt import AiPromptOut, HouseRulesWrite

router = APIRouter(prefix="/admin/ai-prompt", tags=["admin-ai-prompt"])


async def _out(db: DbSession, settings: AppSettings) -> AiPromptOut:
    prompt, now = await build_prompt(db, settings)
    return AiPromptOut(prompt=prompt, generated_at=now, house_rules=await get_house_rules(db))


@router.get("", response_model=AiPromptOut)
async def read_prompt(db: DbSession, settings: AppSettings, _: AdminUser) -> AiPromptOut:
    return await _out(db, settings)


@router.put("/house-rules", response_model=AiPromptOut)
async def update_house_rules(
    body: HouseRulesWrite, db: DbSession, settings: AppSettings, _: AdminUser, __: SameOrigin
) -> AiPromptOut:
    await db.merge(AiPromptSettings(id=1, house_rules=body.house_rules.strip()))
    await db.commit()
    return await _out(db, settings)
