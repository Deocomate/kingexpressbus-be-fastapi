"""One chat turn of the staff assistant.

Kept cheap on purpose:
- the server writes the answer after a change, so a normal request is one model call;
- "ok", "huỷ" and "hoàn tác" never reach the model;
- the model sees the last few messages only, and a session closes by itself.
"""

from __future__ import annotations

import json
import re
import time
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.assistant import actions, setup
from app.application.assistant.prompt import system_prompt
from app.application.assistant.scope import AssistantError, fold
from app.application.assistant.tools import LABELS, TOOLS, AssistantTools, TurnState
from app.application.assistant.trace import Emit, Step, Trace
from app.application.whatsapp.common import utcnow
from app.core.config import Settings
from app.infrastructure.llm.openrouter import ChatModel, LlmError, LlmReply, OpenRouterModel
from app.infrastructure.persistence.models import (
    AssistantAction,
    AssistantMessage,
    AssistantSession,
)

SESSION_IDLE = timedelta(minutes=30)
SESSION_TURNS = 20
HISTORY_MESSAGES = 6
HISTORY_CHARS = 600
MAX_MODEL_CALLS = 5
MAX_CALLS_PER_REPLY = 8
# Together with one model timeout this stays under the 100 s limit of Cloudflare.
MAX_SECONDS = 50
PENDING_FOR = timedelta(minutes=30)
RUNNING_FOR = timedelta(minutes=2)

_CONFIRM = {
    "ok", "oke", "okay", "okie", "dong y", "xac nhan", "lam di", "duyet", "co", "u", "uh",
    "yes", "dung", "dung roi", "ok lam di",
}  # fmt: skip
_CANCEL = {"khong", "huy", "thoi", "bo di", "huy bo", "no", "cancel", "khong lam nua"}
_UNDO = {"hoan tac", "undo", "quay lai", "tra lai nhu cu"}
_CLAIM = re.compile(
    r"\bđã\s+(?:được\s+)?(?:khoá|khóa|đóng|mở|chặn|set|đổi|tăng|giảm|thêm|tạo|xuất|bỏ|xoá|xóa|"
    r"cập nhật|điều chỉnh|áp dụng|hoàn tác)",
    re.I,
)

ERRORS = {
    401: "Khóa OpenRouter không đúng hoặc đã bị tắt. Vào Cài đặt trợ lý để nhập lại.",
    402: "Tài khoản OpenRouter đã hết tiền. Nạp thêm rồi thử lại.",
    403: "OpenRouter từ chối model này (thường do model bị chặn ở Việt Nam). Hãy chọn model khác.",
    404: "OpenRouter không có nơi nào chạy được model này. Hãy chọn model khác.",
    429: "Model đang quá tải. Thử lại sau ít phút.",
}


def error_text(exc: LlmError) -> str:
    return ERRORS.get(exc.code or 0, "Model không trả lời được lúc này. Thử lại sau ít phút.")


def make_model(settings: Settings, session_key: str) -> ChatModel:
    # The same session id keeps requests on one provider, where the prompt is cached.
    return OpenRouterModel(settings, extra_body={"session_id": session_key})


# ---------------------------------------------------------------- sessions


async def current_session(db: AsyncSession, user_id: int) -> AssistantSession | None:
    row = await db.scalar(
        select(AssistantSession)
        .where(AssistantSession.user_id == user_id)
        .order_by(AssistantSession.id.desc())
        .limit(1)
    )
    if row is None or row.turns >= SESSION_TURNS or utcnow() - row.last_at > SESSION_IDLE:
        return None
    return row


async def session_messages(db: AsyncSession, session_id: int) -> list[AssistantMessage]:
    return list(
        await db.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.session_id == session_id)
            .order_by(AssistantMessage.id)
        )
    )


async def actions_of(
    db: AsyncSession, message_ids: list[int]
) -> dict[int, list[AssistantAction]]:
    out: dict[int, list[AssistantAction]] = {}
    rows = await db.scalars(
        select(AssistantAction)
        .where(AssistantAction.message_id.in_(message_ids or [0]))
        .order_by(AssistantAction.id)
    )
    for a in rows:
        out.setdefault(int(a.message_id or 0), []).append(a)
    return out


def visible_status(a: AssistantAction) -> str:
    if a.status == "pending" and utcnow() - a.created_at > PENDING_FOR:
        return "expired"
    return a.status


# ---------------------------------------------------------------- decisions by staff


async def _locked(db: AsyncSession, action_id: int) -> AssistantAction:
    row = await db.scalar(
        select(AssistantAction)
        .where(AssistantAction.id == action_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise AssistantError("Không tìm thấy thao tác này.")
    return row


async def confirm(db: AsyncSession, action_id: int) -> AssistantAction:
    row = await _locked(db, action_id)
    status = visible_status(row)
    if status == "expired":
        raise AssistantError("Yêu cầu này đã quá 30 phút. Hãy nhắn lại.")
    if status != "pending":
        raise AssistantError("Thao tác này đã được xử lý rồi.")
    row.undo = await actions.apply(db, row.kind, row.payload)
    row.summary = actions.done_summary(row.summary, row.undo)
    row.status = "applied"
    return row


async def cancel(db: AsyncSession, action_id: int) -> AssistantAction:
    row = await _locked(db, action_id)
    if row.status != "pending":
        raise AssistantError("Thao tác này đã được xử lý rồi.")
    row.status = "cancelled"
    return row


async def undo(db: AsyncSession, action_id: int) -> AssistantAction:
    row = await _locked(db, action_id)
    if row.status != "applied":
        raise AssistantError("Thao tác này không còn hiệu lực để hoàn tác.")
    await actions.undo(db, row.kind, row.payload, row.undo or {})
    row.status = "undone"
    return row


# ---------------------------------------------------------------- history


_STATUS_FOR_MODEL = {
    "applied": "ĐÃ LÀM",
    "pending": "CHƯA LÀM, CHƯA GHI GÌ, còn chờ nhân viên bấm Xác nhận",
    "expired": "HẾT HẠN, CHƯA LÀM",
    "cancelled": "NHÂN VIÊN HUỶ, CHƯA LÀM",
    "replaced": "ĐÃ BỎ, CHƯA LÀM",
    "undone": "ĐÃ HOÀN TÁC",
}


def build_history(
    rows: list[AssistantMessage], done: dict[int, list[AssistantAction]]
) -> list[dict[str, Any]]:
    """Recent messages; changes are replayed as real tool calls with their current state.

    Plain text such as "đã khoá" would teach the model to answer without a tool.
    """
    recent = rows[-HISTORY_MESSAGES:]
    while recent and recent[0].role != "user":
        recent.pop(0)
    out: list[dict[str, Any]] = []
    for m in recent:
        if m.role == "user":
            out.append({"role": "user", "content": m.body[:HISTORY_CHARS]})
            continue
        acts = done.get(m.id, [])
        if acts:
            out.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"act{a.id:06d}",
                            "type": "function",
                            "function": {
                                "name": a.tool_call["name"],
                                "arguments": json.dumps(
                                    a.tool_call["arguments"], ensure_ascii=False
                                ),
                            },
                        }
                        for a in acts
                    ],
                }
            )
            out += [
                {
                    "role": "tool",
                    "tool_call_id": f"act{a.id:06d}",
                    "content": f"{_STATUS_FOR_MODEL[visible_status(a)]}: {a.summary}",
                }
                for a in acts
            ]
        silent = "Xong." if acts else "(bị gián đoạn)"
        out.append({"role": "assistant", "content": m.body[:HISTORY_CHARS] or silent})
    return out


# ---------------------------------------------------------------- the turn


_CUT_OFF = (
    "[Kiểm tra tự động] Câu trả lời vừa rồi quá dài nên bị cắt, chưa có gì được làm. Đừng suy nghĩ "
    "lại từ đầu: gọi ngay công cụ cần thiết hoặc trả lời một câu ngắn."
)


def _closing_text(state: TurnState) -> str:
    """Changes need no text: the page shows each one with its current status."""
    return f"Đã hoàn tác: {'; '.join(state.undone)}." if state.undone else ""


async def _run_tools(
    tools: AssistantTools, reply: LlmReply, messages: list[dict[str, Any]]
) -> tuple[bool, str]:
    """(whether the turn can end without another model call, last error)."""
    messages.append({"role": "assistant", "content": reply.text, "tool_calls": reply.tool_calls})
    may_end, error = True, ""
    for i, call in enumerate(reply.tool_calls):
        fn = call.get("function") or {}
        if i < MAX_CALLS_PER_REPLY:
            result, last = await tools.call(str(fn.get("name")), fn.get("arguments"))
        else:
            result, last = "LỖI: quá nhiều lệnh một lượt, gọi lại lệnh này", False
        failed = result.startswith("LỖI: ")
        if fn.get("name") == "undo_last" and not failed and i < len(reply.tool_calls) - 1:
            last = True  # the corrected call after it decides
        may_end = may_end and last
        if failed:
            error = result.removeprefix("LỖI: ")
        messages.append({"role": "tool", "tool_call_id": call.get("id") or "", "content": result})
    return may_end, error


def _count(value: int) -> str:
    return f"{value:,}".replace(",", ".")


async def _ask(
    model: ChatModel,
    messages: list[dict[str, Any]],
    answer: AssistantMessage,
    trace: Trace,
    step: Step,
    *,
    show_text: bool,
) -> LlmReply:
    """One model call, shown while it runs and added to the cost of the answer."""

    def on_delta(kind: str, piece: str) -> None:
        if kind == "thinking":
            step.think(piece)
        elif kind == "tool":
            step.log(f"Chọn việc: {LABELS.get(piece, piece)}")
        elif show_text:
            trace.emit({"type": "text", "text": piece})

    try:
        reply = await model.chat(messages, TOOLS, on_delta=on_delta)
    except LlmError as exc:
        step.log(error_text(exc))
        step.end("Không gọi được", ok=False)
        raise
    answer.model = reply.model
    answer.prompt_tokens += reply.prompt_tokens
    answer.cached_tokens += reply.cached_tokens
    answer.completion_tokens += reply.completion_tokens
    answer.cost_usd = Decimal(str(round(float(answer.cost_usd) + reply.cost_usd, 6)))
    step.log(
        f"Đọc {_count(reply.prompt_tokens)} token ({_count(reply.cached_tokens)} từ bộ nhớ đệm), "
        f"viết {_count(reply.completion_tokens)} token"
    )
    return reply


async def _model_turn(
    db: AsyncSession,
    model: ChatModel,
    tools: AssistantTools,
    messages: list[dict[str, Any]],
    answer: AssistantMessage,
    trace: Trace,
    model_name: str,
) -> str:
    """The text of the answer. Raises LlmError or AssistantError."""
    started = time.monotonic()
    used_tools = corrected = cut_off = False
    error = ""
    for _ in range(MAX_MODEL_CALLS):
        if time.monotonic() - started > MAX_SECONDS:
            break
        step = trace.step("think", "Suy nghĩ tiếp" if used_tools or corrected else "Suy nghĩ")
        step.log(f"Đã gửi tới {model_name}, đang chờ trả lời")
        answer.steps = trace.dump()
        await db.commit()  # keeps finished steps; no connection waits for the model
        # Before any tool ran, a text still has to pass the check below.
        reply = await _ask(model, messages, answer, trace, step, show_text=used_tools)
        if reply.finish_reason == "length":
            # Arguments may be cut off as well, so nothing of it is used.
            step.log("Model suy nghĩ quá dài nên câu trả lời bị cắt, không dùng")
            step.end("Làm lại", ok=False)
            if cut_off:
                break
            cut_off = True
            messages.append({"role": "user", "content": _CUT_OFF})
            continue
        if reply.tool_calls:
            used_tools = True
            step.end(f"{len(reply.tool_calls)} việc")
            may_end, error = await _run_tools(tools, reply, messages)
            if may_end:
                return _closing_text(tools.state)
            continue
        text = reply.text.strip()
        if text and (used_tools or not _CLAIM.search(text)):
            step.end("Trả lời")
            return text
        step.log(
            "Câu trả lời nói đã làm nhưng chưa có việc nào chạy, nên không dùng"
            if text
            else "Model trả lời trống"
        )
        step.end("Làm lại", ok=False)
        if corrected:
            break
        corrected = True
        messages += [
            {"role": "assistant", "content": text or "(trống)"},
            {
                "role": "user",
                "content": "[Kiểm tra tự động] Lượt này chưa gọi công cụ nào nên chưa có gì thay "
                "đổi. Hãy gọi công cụ cần thiết, hoặc trả lời mà không nói là đã làm.",
            },
        ]
    if tools.state.actions or tools.state.undone:
        return _closing_text(tools.state)
    if tools.state.tables:
        raise AssistantError(
            "Tôi chưa trả lời được câu này và chưa thay đổi gì. Bảng kèm theo là tình trạng thật "
            "lúc này. Bạn nói rõ cần khoá hay mở tuyến nào, ngày nào nhé."
        )
    raise AssistantError(error or "Tôi chưa làm được yêu cầu này. Hãy ghi rõ tuyến, giờ và ngày.")


async def _shortcut(
    db: AsyncSession, text: str, past: list[AssistantMessage], trace: Trace
) -> str | None:
    """Answers that need no model: confirm, cancel or undo the last change."""
    word = fold(text)
    if word in _UNDO and past:
        step = trace.step("tool", "Hoàn tác")
        undone = await undo_last(db, past[0].session_id)
        for summary in undone:
            step.log(f"Đã trả lại: {summary}")
        step.end("Xong")
        return f"Đã hoàn tác: {'; '.join(undone)}."
    if word not in _CONFIRM | _CANCEL or not past:
        return None
    rows = (await actions_of(db, [past[-1].id])).get(past[-1].id, [])
    waiting = [a.id for a in rows if visible_status(a) == "pending"]
    if not waiting:
        return None
    decide, lead = (confirm, "Đã làm") if word in _CONFIRM else (cancel, "Không làm nữa")
    step = trace.step("tool", "Thực hiện" if decide is confirm else "Huỷ yêu cầu")
    done = [(await decide(db, i)).summary for i in waiting]
    for summary in done:
        step.log(summary)
    step.end("Đã làm" if decide is confirm else "Chưa thay đổi gì")
    return f"{lead}: {'; '.join(done)}."


async def undo_last(db: AsyncSession, session_id: int) -> list[str]:
    """Undo everything the latest message with a change did."""
    in_session = (
        select(AssistantAction.id, AssistantAction.message_id)
        .join(AssistantMessage, AssistantMessage.id == AssistantAction.message_id)
        .where(AssistantMessage.session_id == session_id, AssistantAction.status == "applied")
        .order_by(AssistantAction.id.desc())
    )
    rows = (await db.execute(in_session)).all()
    if not rows:
        raise AssistantError(
            "Phiên này chưa có thao tác nào để hoàn tác. Thao tác cũ nằm trong Nhật ký thao tác."
        )
    undone = [await undo(db, i) for i, message_id in rows if message_id == rows[0][1]]
    await db.flush()
    return [f"{a.summary}{await _still_closed(db, a)}" for a in undone]


async def _still_closed(db: AsyncSession, a: AssistantAction) -> str:
    """Trips can stay closed after an undo, by a closure that was there before."""
    if a.kind != "close":
        return ""
    left = await actions.closures_text(
        db, a.payload["trip_ids"], actions._ranges(a.payload["ranges"])
    )
    return f". Vẫn còn khoá từ trước, không thuộc lệnh này: {left}" if left else ""


async def _answer(
    db: AsyncSession,
    settings: Settings,
    session: AssistantSession,
    past: list[AssistantMessage],
    text: str,
    answer: AssistantMessage,
    trace: Trace,
) -> str:
    async with db.begin_nested():
        quick = await _shortcut(db, text, past, trace)
    if quick is not None:
        return quick
    step = trace.step("read", "Đọc dữ liệu")
    row = await setup.get_row(db)
    if setup.key_source(settings, row) == "none":
        raise AssistantError("Chưa có khóa OpenRouter. Vào Cài đặt trợ lý để nhập.")
    if await setup.spent_today(db, settings) >= float(row.daily_budget_usd):
        raise AssistantError(
            f"Trợ lý đã dùng hết ngân sách AI hôm nay (${row.daily_budget_usd}). "
            "Tăng ngân sách trong Cài đặt trợ lý hoặc chờ sang ngày mai."
        )

    async def undo_in_chat() -> list[str]:
        return await undo_last(db, session.id)

    tools = AssistantTools(
        db,
        settings,
        user_id=session.user_id,
        message_id=answer.id,
        text=text,
        heard="\n".join([*(m.body for m in past if m.role == "user"), text]),
        confirm_mode=row.confirm_mode,
        undo_last=undo_in_chat,
        trace=trace,
    )
    catalog = await tools.catalog()
    messages = [
        {"role": "system", "content": system_prompt(catalog, tools.today)},
        *build_history(past, await actions_of(db, [m.id for m in past])),
        {"role": "user", "content": text},
    ]
    step.log(f"{len(catalog.trips)} chuyến đang chạy trên {len(catalog.route_sizes)} tuyến")
    if past:
        step.log(f"{min(len(past), HISTORY_MESSAGES)} tin gần nhất của phiên này")
    step.end(f"{len(catalog.trips)} chuyến")
    chosen = setup.model_settings(settings, row)
    model = make_model(chosen, f"keb-assistant-{session.id}")
    try:
        body = await _model_turn(
            db, model, tools, messages, answer, trace, chosen.openrouter_model
        )
    except LlmError as exc:
        if not (tools.state.actions or tools.state.undone):
            raise AssistantError(error_text(exc)) from exc
        body = f"{_closing_text(tools.state)} Phần còn lại chưa làm được: {error_text(exc)}".strip()
    finally:
        answer.tables = tools.state.tables or None
    if tools.state.actions:
        # A new request takes the place of an older one nobody confirmed.
        await db.execute(
            update(AssistantAction)
            .where(
                AssistantAction.message_id.in_([m.id for m in past] or [0]),
                AssistantAction.status == "pending",
            )
            .values(status="replaced")
        )
    return body


async def chat(
    db: AsyncSession,
    settings: Settings,
    *,
    user_id: int,
    text: str,
    new_session: bool = False,
    emit: Emit | None = None,
) -> AssistantSession:
    """Store the message, act on it and store the answer. Commits.

    `emit` receives every step while it happens, see trace.py.
    """
    trace = Trace(emit)
    session = None if new_session else await current_session(db, user_id)
    if session is None:
        session = AssistantSession(user_id=user_id, turns=0)
        db.add(session)
        await db.flush()
    past = await session_messages(db, session.id)
    session.turns += 1
    session.last_at = utcnow()
    question = AssistantMessage(session_id=session.id, role="user", body=text)
    db.add(question)
    await db.flush()
    # Stored first: every change is logged against it in the transaction that makes it.
    answer = AssistantMessage(
        session_id=session.id,
        role="assistant",
        body="",
        prompt_tokens=0,
        cached_tokens=0,
        completion_tokens=0,
        cost_usd=Decimal(0),
    )
    db.add(answer)
    await db.commit()
    trace.emit({"type": "start", "question_id": question.id})
    answer_id = answer.id
    try:
        answer.body = await _answer(db, settings, session, past, text, answer, trace)
    except AssistantError as exc:
        answer.body, answer.is_error = str(exc), True
    except Exception:
        # Without an end the page would show it as still running.
        await db.rollback()
        trace.stop()
        await db.execute(
            update(AssistantMessage)
            .where(AssistantMessage.id == answer_id)
            .values(
                body="Có lỗi khi xử lý. Kiểm tra Nhật ký thao tác rồi nhắn lại.",
                is_error=True,
                steps=trace.dump(),
                duration_ms=trace.elapsed(),
            )
        )
        await db.commit()
        raise
    trace.stop()
    answer.steps, answer.duration_ms = trace.dump(), trace.elapsed()
    session.last_at = utcnow()
    await db.commit()
    return session


def is_running(m: AssistantMessage) -> bool:
    """Still being answered; a restart of the server can leave one unfinished."""
    return (
        m.role == "assistant"
        and m.duration_ms is None
        and not m.body
        and utcnow() - m.created_at < RUNNING_FOR
    )
