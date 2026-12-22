"""SePay bank-transfer automation (my.sepay.vn): VietQR checkout + webhook.

The customer transfers to our own bank account using a VietQR whose memo holds
``{prefix}{booking_code}``. SePay watches the account and POSTs every incoming
transaction to our webhook (``Authorization: Apikey <key>``); we match the memo
back to a booking and mark it paid.
"""

from __future__ import annotations

import hmac
import logging
import re
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import booking_notes as notes
from app.application.booking import payment_expiry
from app.application.booking.booking_shared import _utcnow
from app.core.config import Settings
from app.infrastructure.persistence.models import Booking

logger = logging.getLogger(__name__)

# Current codes (WEB + 8 digits) first, then the 16-character codes of older
# bookings that may still be waiting for a transfer.
BOOKING_CODE_PATTERN = r"WEB[0-9]{8}|[A-Z0-9]{16}"
# VietinBank personal/household accounts only reach SePay when the memo
# contains "SEVQR" (SePay QR docs).
_SEVQR_BANKS = {"vietinbank", "icb", "ctg", "970415"}
_OK = {"success": True}


def transfer_content(booking_code: str, settings: Settings) -> str:
    content = f"{settings.sepay_payment_prefix}{booking_code}"
    if settings.sepay_bank_name.strip().lower() in _SEVQR_BANKS:
        content = f"SEVQR {content}"
    return content


def qr_image_url(*, amount: int, content: str, settings: Settings) -> str:
    query = urlencode(
        {
            "acc": settings.sepay_bank_account.strip(),
            "bank": settings.sepay_bank_name.strip(),
            "amount": str(int(amount)),
            "des": content,
            "template": "compact",
        }
    )
    return f"{settings.sepay_qr_base_url}?{query}"


def checkout_info(booking: Booking, settings: Settings) -> dict[str, Any]:
    """Bank-transfer instructions for a confirmed, unpaid online booking."""
    if not settings.sepay_enabled:
        raise PermissionError("Bank transfer payment is not configured")
    if booking.status != "confirmed":
        raise PermissionError("Booking must be confirmed before payment")
    if booking.payment_method != "online_banking":
        raise PermissionError("Booking payment method must be online_banking")
    if booking.payment_status == "paid":
        raise PermissionError("Booking is already paid")

    amount = int(booking.total_price)
    content = transfer_content(booking.booking_code, settings)
    return {
        "booking_code": booking.booking_code,
        "amount": amount,
        "bank_name": settings.sepay_bank_name.strip(),
        "account_number": settings.sepay_bank_account.strip(),
        "account_name": settings.sepay_account_name.strip() or None,
        "transfer_content": content,
        "qr_url": qr_image_url(amount=amount, content=content, settings=settings),
        "expires_at": payment_expiry.as_utc(
            payment_expiry.payment_deadline(booking, settings)
        ),
    }


def verify_webhook_auth(authorization: str | None, settings: Settings) -> bool:
    key = settings.sepay_webhook_api_key.strip()
    if not key or not isinstance(authorization, str):
        return False
    return hmac.compare_digest(authorization.strip(), f"Apikey {key}")


def extract_booking_codes(payload: dict[str, Any], prefix: str) -> list[str]:
    """Find ``{prefix}{booking code}`` in the SePay code / memo / bank description.

    Banks may change case or strip separators, so compare on upper-case
    alphanumerics only.
    """
    pattern = re.compile(re.escape(prefix.upper()) + rf"({BOOKING_CODE_PATTERN})")
    found: list[str] = []
    for field in ("code", "content", "description"):
        value = payload.get(field)
        if not isinstance(value, str):
            continue
        compact = re.sub(r"[^A-Z0-9]", "", value.upper())
        for match in pattern.finditer(compact):
            if match.group(1) not in found:
                found.append(match.group(1))
    return found


def _to_int(value: Any) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return 0


def _note_once(booking: Booking, tx_id: str, message: str) -> None:
    tag = f"GD {tx_id}"
    if notes.notes_contain(booking.notes, tag):
        return
    booking.notes = notes.append_note(
        booking.notes, f"{notes.NOTE_SEPAY_PAYMENT_PREFIX}{message} ({tag})"
    )
    booking.updated_at = _utcnow()


async def handle_sepay_webhook(
    db: AsyncSession,
    *,
    payload: dict[str, Any],
    authorization: str | None,
    settings: Settings,
) -> tuple[int, dict[str, Any], int | None]:
    """Return (http_status, body, booking_id_for_payment_success_mail).

    SePay treats only HTTP 200/201 with ``{"success": true}`` as delivered, so
    every authenticated request is acknowledged — including ones we ignore —
    to stop retries for transactions that are not ours.
    """
    if not verify_webhook_auth(authorization, settings):
        logger.warning("SePay webhook rejected: invalid API key.")
        return 401, {"success": False, "message": "Unauthorized"}, None

    tx_id = str(payload.get("id") or "")
    if payload.get("transferType") != "in":
        return 200, _OK, None

    account = settings.sepay_bank_account.strip()
    received_on = {
        str(payload.get("accountNumber") or "").strip(),
        str(payload.get("subAccount") or "").strip(),
    }
    if account and account not in received_on:
        logger.info("SePay webhook ignored: other bank account.", extra={"tx": tx_id})
        return 200, _OK, None

    amount = _to_int(payload.get("transferAmount"))
    codes = extract_booking_codes(payload, settings.sepay_payment_prefix)
    if amount <= 0 or not codes:
        logger.info("SePay webhook ignored: no booking code.", extra={"tx": tx_id})
        return 200, _OK, None

    booking = (
        await db.execute(
            select(Booking)
            .where(Booking.booking_code.in_(codes))
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if booking is None:
        logger.warning(
            "SePay webhook: booking not found.", extra={"codes": codes, "tx": tx_id}
        )
        return 200, _OK, None

    amount_text = f"{amount:,}".replace(",", ".") + "đ"
    if booking.payment_status == "paid":
        if booking.payment_transaction_id != tx_id:
            _note_once(
                booking,
                tx_id,
                f"Nhận thêm {amount_text} cho vé đã thanh toán — kiểm tra hoàn tiền",
            )
            await db.flush()
        return 200, _OK, None

    if booking.status != "confirmed" or booking.payment_method != "online_banking":
        if booking.status == "cancelled":
            message = f"Nhận {amount_text} sau khi vé đã hủy — kiểm tra hoàn tiền"
        else:
            message = (
                f"Nhận {amount_text} khi vé đang {booking.status}/{booking.payment_method}"
                " — cần xử lý thủ công"
            )
        _note_once(booking, tx_id, message)
        await db.flush()
        return 200, _OK, None

    total = int(booking.total_price)
    if amount < total:
        _note_once(
            booking,
            tx_id,
            f"Nhận {amount_text}, thiếu so với tổng {total:,}đ".replace(",", ".")
            + " — cần xử lý thủ công",
        )
        await db.flush()
        return 200, _OK, None

    booking.payment_status = "paid"
    booking.payment_transaction_id = tx_id or None
    booking.payment_log = payload
    booking.paid_amount = total
    booking.paid_via = "bank_transfer"
    booking.paid_at = _utcnow()
    booking.updated_at = booking.paid_at
    await db.flush()
    logger.info(
        "SePay webhook marked booking as paid.",
        extra={"booking_id": booking.id, "tx": tx_id, "amount": amount},
    )
    return 200, _OK, int(booking.id)
