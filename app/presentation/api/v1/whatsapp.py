"""Webhook called by Meta (WhatsApp Cloud API)."""

from __future__ import annotations

import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.application.whatsapp.inbound import handle_webhook
from app.core.deps import AppSettings, DbSession
from app.infrastructure.whatsapp.client import verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])

MAX_BODY = 3 * 1024 * 1024  # Meta's documented maximum payload


@router.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(
    settings: AppSettings,
    mode: Annotated[str, Query(alias="hub.mode")] = "",
    token: Annotated[str, Query(alias="hub.verify_token")] = "",
    challenge: Annotated[str, Query(alias="hub.challenge")] = "",
) -> str:
    expected = settings.whatsapp_verify_token.strip()
    if (
        not expected
        or mode != "subscribe"
        or not hmac.compare_digest(token.encode(), expected.encode())
    ):
        raise HTTPException(403, detail="Forbidden")
    return challenge


@router.post("/webhook")
async def receive_webhook(
    request: Request,
    db: DbSession,
    settings: AppSettings,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise HTTPException(413, detail="Payload too large")
    if not settings.whatsapp_enabled or not verify_signature(
        bytes(raw), x_hub_signature_256, settings.whatsapp_app_secret
    ):
        raise HTTPException(403, detail="Forbidden")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, detail="Invalid JSON") from exc
    if isinstance(payload, dict):
        await handle_webhook(db, payload, settings)
    return {"status": "ok"}
