"""Admin: staff assistant chat, its log of changes and the OpenRouter setup."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import timezone
from decimal import Decimal

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.application.assistant import agent, setup
from app.application.assistant.scope import AssistantError
from app.application.catalog.admin_list import paginate
from app.core.config import Settings
from app.core.deps import AppSettings, DbSession
from app.core.rate_limit import rate_limiter
from app.infrastructure.llm.openrouter import LlmError
from app.infrastructure.persistence.models import AssistantAction, AssistantSession, User
from app.infrastructure.persistence.session import AsyncSessionLocal
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.admin_assistant import (
    ActionOut,
    AssistantSettingsOut,
    AssistantSettingsWrite,
    ChatIn,
    ChatOut,
    MessageOut,
    ModelOut,
    ModelTestIn,
    ModelTestOut,
)
from app.presentation.schemas.admin_common import Paginated

router = APIRouter(prefix="/admin/assistant", tags=["admin-assistant"])

logger = logging.getLogger(__name__)

# Keeps running turns alive: asyncio itself only holds weak references.
_turns: set[asyncio.Task] = set()

_MODELS_TTL = 3600
_models: tuple[float, list[ModelOut]] = (0.0, [])

_PING = {
    "type": "function",
    "function": {
        "name": "close_trip",
        "description": "Close one trip",
        "parameters": {
            "type": "object",
            "properties": {"route": {"type": "string"}, "time": {"type": "string"}},
            "required": ["route", "time"],
        },
    },
}


# ── Setup ──────────────────────────────────────────────────────────────────


async def _settings_out(db: DbSession, settings: AppSettings) -> AssistantSettingsOut:
    row = await setup.get_row(db)
    return AssistantSettingsOut(
        key_source=setup.key_source(settings, row),
        key_hint=setup.key_hint(settings, row),
        model=row.model,
        default_model=settings.openrouter_model,
        fallback_model=row.fallback_model,
        daily_budget_usd=float(row.daily_budget_usd),
        spent_today_usd=await setup.spent_today(db, settings),
        confirm_mode=row.confirm_mode,
    )


@router.get("/settings", response_model=AssistantSettingsOut)
async def read_settings(
    db: DbSession, settings: AppSettings, _: AdminUser
) -> AssistantSettingsOut:
    return await _settings_out(db, settings)


@router.put("/settings", response_model=AssistantSettingsOut)
async def update_settings(
    body: AssistantSettingsWrite,
    db: DbSession,
    settings: AppSettings,
    _: AdminUser,
    __: SameOrigin,
) -> AssistantSettingsOut:
    row = await setup.get_row(db)
    if body.api_key is not None:
        key = body.api_key.strip()
        row.api_key_encrypted = setup.encrypt_key(settings, key) if key else ""
    row.model = body.model.strip()
    row.fallback_model = body.fallback_model.strip()
    row.daily_budget_usd = Decimal(str(round(body.daily_budget_usd, 2)))
    row.confirm_mode = body.confirm_mode
    db.add(row)
    await db.commit()
    return await _settings_out(db, settings)


@router.post("/settings/test", response_model=ModelTestOut)
async def test_model(
    body: ModelTestIn, db: DbSession, settings: AppSettings, user: AdminUser, __: SameOrigin
) -> ModelTestOut:
    """One real, tiny call: the key works, the model is reachable and can call tools."""
    rate_limiter.hit(f"assistant-test:{user.id}", limit=10)
    row = await setup.get_row(db)
    if not (body.api_key or "").strip() and setup.key_source(settings, row) == "none":
        return ModelTestOut(ok=False, message="Chưa có khóa OpenRouter.")
    chosen = setup.model_settings(
        settings, row, api_key=body.api_key, model=body.model.strip() or row.model or None
    )
    await db.commit()
    started = time.monotonic()
    try:
        reply = await agent.make_model(chosen, "keb-assistant-test").chat(
            [{"role": "user", "content": "Khoá chuyến Hà Nội - Sapa lúc 22:00. Hãy gọi công cụ."}],
            [_PING],
        )
    except LlmError as exc:
        return ModelTestOut(ok=False, message=agent.error_text(exc), model=chosen.openrouter_model)
    called = bool(reply.tool_calls)
    return ModelTestOut(
        ok=called,
        message="Kết nối tốt, model gọi được công cụ."
        if called
        else "Kết nối được nhưng model không gọi công cụ. Hãy chọn model khác.",
        model=reply.model,
        seconds=round(time.monotonic() - started, 1),
        cost_usd=reply.cost_usd,
    )


@router.get("/models", response_model=list[ModelOut])
async def list_models(settings: AppSettings, _: AdminUser) -> list[ModelOut]:
    """OpenRouter models that can call tools, cheapest first. Public list, kept for an hour."""
    global _models
    if _models[1] and time.monotonic() - _models[0] < _MODELS_TTL:
        return _models[1]
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            res = await client.get(f"{settings.openrouter_api_base.rstrip('/')}/models")
            res.raise_for_status()
            data = res.json()["data"]
        found = [
            ModelOut(
                id=m["id"],
                name=m.get("name") or m["id"],
                input_usd=round(float(m["pricing"]["prompt"]) * 1e6, 3),
                output_usd=round(float(m["pricing"]["completion"]) * 1e6, 3),
            )
            for m in data
            if "tools" in (m.get("supported_parameters") or [])
            and float(m["pricing"]["prompt"]) >= 0
            and not m["id"].endswith(":batch")
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, detail="Không tải được danh sách model từ OpenRouter.") from exc
    found.sort(key=lambda m: (m.input_usd + m.output_usd, m.id))
    _models = (time.monotonic(), found)
    return found


# ── Chat ───────────────────────────────────────────────────────────────────


def _action_out(a: AssistantAction, user_name: str | None = None) -> ActionOut:
    return ActionOut(
        id=a.id,
        kind=a.kind,
        status=agent.visible_status(a),
        summary=a.summary,
        card=a.card,
        created_at=a.created_at.replace(tzinfo=timezone.utc),
        user_name=user_name,
        booking_id=(a.undo or {}).get("booking_id") if a.status == "applied" else None,
    )


async def _chat_out(
    db: DbSession, settings: AppSettings, session: AssistantSession | None
) -> ChatOut:
    ready = setup.key_source(settings, await setup.get_row(db)) != "none"
    if session is None:
        return ChatOut(
            session_id=None,
            messages=[],
            turns_left=agent.SESSION_TURNS,
            tokens=0,
            cost_usd=0,
            ready=ready,
        )
    rows = await agent.session_messages(db, session.id)
    done = await agent.actions_of(db, [m.id for m in rows])
    return ChatOut(
        session_id=session.id,
        messages=[
            MessageOut(
                id=m.id,
                role=m.role,
                body=m.body,
                is_error=m.is_error,
                tables=m.tables or [],
                actions=[_action_out(a) for a in done.get(m.id, [])],
                steps=m.steps or [],
                duration_ms=m.duration_ms,
                running=agent.is_running(m),
                created_at=m.created_at.replace(tzinfo=timezone.utc),
            )
            for m in rows
        ],
        turns_left=max(0, agent.SESSION_TURNS - session.turns),
        tokens=sum(m.prompt_tokens + m.completion_tokens for m in rows),
        cost_usd=float(sum(m.cost_usd for m in rows)),
        ready=ready,
    )


@router.get("/chat", response_model=ChatOut)
async def read_chat(db: DbSession, settings: AppSettings, user: AdminUser) -> ChatOut:
    return await _chat_out(db, settings, await agent.current_session(db, user.id))


def _checked_text(body: ChatIn, user: User) -> str:
    rate_limiter.hit(f"assistant:{user.id}", limit=20)
    text = body.message.strip()
    if not text:
        raise HTTPException(422, detail="Tin nhắn trống.")
    return text


@router.post("/chat", response_model=ChatOut)
async def send_message(
    body: ChatIn, db: DbSession, settings: AppSettings, user: AdminUser, __: SameOrigin
) -> ChatOut:
    text = _checked_text(body, user)
    session = await agent.chat(
        db, settings, user_id=user.id, text=text, new_session=body.new_session
    )
    return await _chat_out(db, settings, session)


async def turn_events(
    settings: Settings, *, user_id: int, text: str, new_session: bool
) -> AsyncIterator[dict]:
    """Runs one turn in its own task, so a closed page never stops it half way."""
    events: asyncio.Queue[dict | None] = asyncio.Queue()

    async def run() -> None:
        try:
            async with AsyncSessionLocal() as db:
                session = await agent.chat(
                    db,
                    settings,
                    user_id=user_id,
                    text=text,
                    new_session=new_session,
                    emit=events.put_nowait,
                )
                chat = await _chat_out(db, settings, session)
            events.put_nowait({"type": "done", "chat": chat.model_dump(mode="json")})
        except Exception:
            logger.exception("Assistant turn failed")
            detail = "Có lỗi khi xử lý. Kiểm tra Nhật ký thao tác rồi nhắn lại."
            events.put_nowait({"type": "error", "detail": detail})
        finally:
            events.put_nowait(None)

    task = asyncio.create_task(run())
    _turns.add(task)
    task.add_done_callback(_turns.discard)
    while (event := await events.get()) is not None:
        yield event


@router.post("/chat/stream")
async def stream_message(
    body: ChatIn, db: DbSession, settings: AppSettings, user: AdminUser, __: SameOrigin
) -> StreamingResponse:
    """The same turn as POST /chat, with every step sent as it happens."""
    text = _checked_text(body, user)
    turn = turn_events(settings, user_id=user.id, text=text, new_session=body.new_session)
    await db.commit()  # the turn has its own connection; do not hold this one

    async def lines() -> AsyncIterator[str]:
        async for event in turn:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        lines(),
        media_type="text/event-stream",
        # Without these a proxy may collect the steps and deliver them all at once.
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


# ── Changes ────────────────────────────────────────────────────────────────


@router.get("/actions", response_model=Paginated[ActionOut])
async def list_actions(
    db: DbSession, _: AdminUser, page: int = 1, page_size: int = 25
) -> Paginated[ActionOut]:
    stmt = (
        select(AssistantAction, User.name)
        .outerjoin(User, AssistantAction.user_id == User.id)
        .order_by(AssistantAction.id.desc())
    )
    rows, total = await paginate(db, stmt, page=page, page_size=page_size, as_rows=True)
    return Paginated(
        items=[_action_out(a, name) for a, name in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def _decide(db: DbSession, step, action_id: int) -> ActionOut:
    try:
        row = await step(db, action_id)
        await db.commit()
    except AssistantError as exc:
        await db.rollback()
        raise HTTPException(409, detail=str(exc)) from exc
    return _action_out(row)


@router.post("/actions/{action_id}/confirm", response_model=ActionOut)
async def confirm_action(
    action_id: int, db: DbSession, _: AdminUser, __: SameOrigin
) -> ActionOut:
    return await _decide(db, agent.confirm, action_id)


@router.post("/actions/{action_id}/cancel", response_model=ActionOut)
async def cancel_action(action_id: int, db: DbSession, _: AdminUser, __: SameOrigin) -> ActionOut:
    return await _decide(db, agent.cancel, action_id)


@router.post("/actions/{action_id}/undo", response_model=ActionOut)
async def undo_action(action_id: int, db: DbSession, _: AdminUser, __: SameOrigin) -> ActionOut:
    return await _decide(db, agent.undo, action_id)
