"""Meta WhatsApp Cloud API: webhook signature check and sending messages."""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any, Protocol

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

MAX_TEXT = 4096


class WhatsAppSendError(Exception):
    """Meta refused the message, or the outcome is unknown (network error)."""


class WhatsAppSender(Protocol):
    async def send_text(self, *, wa_id: str | None, user_id: str | None, body: str) -> str: ...

    async def send_image(
        self, *, wa_id: str | None, user_id: str | None, url: str, caption: str
    ) -> str: ...


def verify_signature(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    secret = app_secret.strip()
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header[7:].strip().encode())


class CloudApiSender:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def _send(
        self, *, wa_id: str | None, user_id: str | None, content: dict[str, Any]
    ) -> str:
        s = self._settings
        if not s.whatsapp_enabled:
            raise WhatsAppSendError("WhatsApp chưa được cấu hình")
        target = {"to": wa_id} if wa_id else {"recipient": user_id}
        url = (
            f"{s.whatsapp_api_base.rstrip('/')}/{s.whatsapp_phone_number_id.strip()}/messages"
        )
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                res = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {s.whatsapp_access_token.strip()}"},
                    json={
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        **target,
                        **content,
                    },
                )
            data = res.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise WhatsAppSendError(f"Không gọi được Meta: {type(exc).__name__}") from exc
        if res.status_code >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            err = err if isinstance(err, dict) else {}
            raise WhatsAppSendError(
                f"Meta {res.status_code} #{err.get('code')}: {err.get('message', '')}"[:480]
            )
        try:
            return str(data["messages"][0]["id"])
        except (KeyError, IndexError, TypeError) as exc:
            raise WhatsAppSendError("Meta trả về thiếu mã tin nhắn") from exc

    async def send_text(self, *, wa_id: str | None, user_id: str | None, body: str) -> str:
        return await self._send(
            wa_id=wa_id,
            user_id=user_id,
            content={"type": "text", "text": {"body": body[:MAX_TEXT], "preview_url": False}},
        )

    async def send_image(
        self, *, wa_id: str | None, user_id: str | None, url: str, caption: str
    ) -> str:
        return await self._send(
            wa_id=wa_id,
            user_id=user_id,
            content={"type": "image", "image": {"link": url, "caption": caption[:1024]}},
        )
