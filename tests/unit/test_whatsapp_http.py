"""Requests sent to OpenRouter and Meta, and how their errors are read."""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.config import Settings
from app.infrastructure.llm.openrouter import LlmError, OpenRouterModel
from app.infrastructure.whatsapp.client import CloudApiSender, WhatsAppSendError

SETTINGS = Settings(
    app_env="test",
    openrouter_api_key="or-key",
    openrouter_model="a/main",
    openrouter_fallback_models="b/backup",
    whatsapp_access_token="wa-token",
    whatsapp_phone_number_id="111",
    whatsapp_app_secret="s",
    whatsapp_verify_token="v",
)


@pytest.fixture
def remote(monkeypatch):
    """Replace the network: set `remote.reply`, read `remote.request`."""

    class Remote:
        reply = (200, {})
        request: httpx.Request

        def __call__(self, request: httpx.Request) -> httpx.Response:
            self.request = request
            status, body = self.reply
            return httpx.Response(status, json=body)

    fake = Remote()
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake), **kw)
    )
    return fake


async def test_openrouter_request_and_reply(remote) -> None:
    message = {"content": None, "tool_calls": [{"id": "1", "function": {"name": "x"}}]}
    remote.reply = (200, {
        "model": "b/backup",
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": {"cost": 0.0012},
    })
    reply = await OpenRouterModel(SETTINGS).chat([{"role": "user", "content": "hi"}], [])
    assert (reply.text, reply.model, reply.cost_usd) == ("", "b/backup", 0.0012)
    assert reply.tool_calls[0]["id"] == "1"
    sent = json.loads(remote.request.content)
    assert str(remote.request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert remote.request.headers["authorization"] == "Bearer or-key"
    assert sent["models"] == ["a/main", "b/backup"]
    assert sent["provider"]["data_collection"] == "deny"


@pytest.mark.parametrize(
    ("status", "body", "retryable"),
    [
        (401, {"error": {"code": 401}}, False),
        (402, {"error": {"code": 402}}, False),
        (429, {"error": {"code": 429}}, True),
        (200, {"error": {"code": 502}}, True),
        (200, {"choices": []}, True),
    ],
)
async def test_openrouter_errors(remote, status: int, body: dict, retryable: bool) -> None:
    remote.reply = (status, body)
    with pytest.raises(LlmError) as exc:
        await OpenRouterModel(SETTINGS).chat([], [])
    assert exc.value.retryable is retryable
    assert "or-key" not in str(exc.value)


async def test_whatsapp_send(remote) -> None:
    remote.reply = (200, {"messages": [{"id": "wamid.1"}]})
    sender = CloudApiSender(SETTINGS)
    assert await sender.send_text(wa_id="849", user_id="VN.1", body="Chào") == "wamid.1"
    sent = json.loads(remote.request.content)
    assert remote.request.url.path == "/v27.0/111/messages"
    assert (sent["to"], sent["text"]["body"], "recipient" in sent) == ("849", "Chào", False)

    await sender.send_image(wa_id=None, user_id="VN.1", url="https://q", caption="c")
    sent = json.loads(remote.request.content)
    assert (sent["recipient"], sent["image"]["link"], "to" in sent) == ("VN.1", "https://q", False)


async def test_whatsapp_error_keeps_metas_reason(remote) -> None:
    remote.reply = (400, {"error": {"code": 131047, "message": "Re-engagement message"}})
    with pytest.raises(WhatsAppSendError, match="131047"):
        await CloudApiSender(SETTINGS).send_text(wa_id="849", user_id=None, body="x")
