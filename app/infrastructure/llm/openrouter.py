"""OpenRouter chat completions with tool calling."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.config import Settings

# Called while the answer arrives: ("thinking" | "text" | "tool", piece or tool name).
OnDelta = Callable[[str, str], None]

# Charged when OpenRouter leaves out usage.cost, so the budget still moves.
UNKNOWN_COST_USD = 0.01


class LlmError(Exception):
    def __init__(self, message: str, *, retryable: bool, code: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code  # HTTP-like status from OpenRouter, None = no usable answer


@dataclass
class LlmReply:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str = "stop"
    model: str = ""
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_delta: OnDelta | None = None,
    ) -> LlmReply: ...


async def _read_stream(res: httpx.Response, on_delta: OnDelta) -> dict[str, Any]:
    """Collects a streamed answer into the shape of a normal one."""
    text, finish, calls = "", None, {}
    out: dict[str, Any] = {}
    async for line in res.aiter_lines():
        data = line.removeprefix("data:").strip()
        if not line.startswith("data:") or data == "[DONE]":
            continue  # blank lines and ": OPENROUTER PROCESSING"
        chunk = json.loads(data)
        if chunk.get("error"):
            return chunk
        out["model"] = chunk.get("model") or out.get("model")
        out["usage"] = chunk.get("usage") or out.get("usage")
        for choice in chunk.get("choices") or []:
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            if piece := delta.get("reasoning"):
                on_delta("thinking", piece)
            if piece := delta.get("content"):
                text += piece
                on_delta("text", piece)
            for part in delta.get("tool_calls") or []:
                call = calls.setdefault(
                    part.get("index", 0),
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                fn = part.get("function") or {}
                call["id"] = part.get("id") or call["id"]
                call["function"]["arguments"] += fn.get("arguments") or ""
                if fn.get("name") and not call["function"]["name"]:
                    call["function"]["name"] = fn["name"]
                    on_delta("tool", fn["name"])
    if finish is None:
        raise ValueError("stream broke off")
    message = {"content": text, "tool_calls": [calls[i] for i in sorted(calls)]}
    return {**out, "choices": [{"message": message, "finish_reason": finish}]}


class OpenRouterModel:
    def __init__(
        self,
        settings: Settings,
        *,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self._settings = settings
        self._extra_body = extra_body or {}

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_delta: OnDelta | None = None,
    ) -> LlmReply:
        s = self._settings
        if not s.openrouter_api_key.strip():
            raise LlmError("OPENROUTER_API_KEY is not set", retryable=False)
        body: dict[str, Any] = {
            "model": s.openrouter_model.strip(),
            "messages": messages,
            "tools": tools,
            "max_tokens": s.openrouter_max_tokens,
            # Customer chats must not be stored for training (Meta terms 4.7).
            "provider": {"data_collection": "deny", "require_parameters": True},
        }
        fallbacks = [m.strip() for m in s.openrouter_fallback_models.split(",") if m.strip()]
        if fallbacks:
            body["models"] = [body["model"], *fallbacks]
        body.update(self._extra_body)
        try:
            # Whole-request limit: httpx only times out between two reads.
            async with (
                asyncio.timeout(s.openrouter_timeout_seconds),
                httpx.AsyncClient(timeout=s.openrouter_timeout_seconds) as client,
            ):
                request = client.build_request(
                    "POST",
                    f"{s.openrouter_api_base.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {s.openrouter_api_key.strip()}"},
                    json={**body, "stream": True} if on_delta else body,
                )
                res = await client.send(request, stream=on_delta is not None)
                if on_delta and res.status_code < 400:
                    data = await _read_stream(res, on_delta)
                else:
                    await res.aread()
                    data = res.json()
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise LlmError(f"OpenRouter: {type(exc).__name__}", retryable=True) from exc
        # OpenRouter can report a provider failure inside a 200 response.
        error = data.get("error") if isinstance(data, dict) else None
        if res.status_code >= 400 or error:
            code = error.get("code") if isinstance(error, dict) else None
            code = code if isinstance(code, int) else res.status_code
            raise LlmError(
                f"OpenRouter error {code}",
                retryable=code in (408, 429) or code >= 500,
                code=code,
            )
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError("OpenRouter: unexpected response", retryable=True) from exc
        usage = data.get("usage") or {}
        cost = usage.get("cost")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        return LlmReply(
            text=message.get("content") or "",
            tool_calls=message.get("tool_calls") or [],
            finish_reason=choice.get("finish_reason") or "stop",
            model=str(data.get("model") or body["model"])[:120],
            cost_usd=float(cost) if isinstance(cost, (int, float)) else UNKNOWN_COST_USD,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int(cached or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )
