"""Public payment status + SePay bank-transfer checkout/return/webhook endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.application.booking import booking_admin_query as booking_query
from app.application.booking import payment_expiry
from app.core.deps import AppSettings, DbSession
from app.core.rate_limit import client_ip, rate_limiter
from app.infrastructure.payments import sepay as sepay_svc
from app.infrastructure.persistence.session import AsyncSessionLocal
from app.infrastructure.storage import signed_urls
from app.presentation.api.v1.bookings._shared import (
    bg_mail,
    block_code_guessing,
    count_unknown_code,
    issue_success_url,
    success_path_template,
)
from app.presentation.schemas.booking import (
    PaymentStatusOut,
    SepayCheckoutOut,
    SignedSuccessVerifyIn,
    SignedSuccessVerifyOut,
)

router = APIRouter(tags=["bookings"])


@router.get("/payments/status/{code}", response_model=PaymentStatusOut)
async def payment_status(
    code: str, request: Request, db: DbSession, settings: AppSettings
) -> PaymentStatusOut:
    rate_limiter.hit(f"payment:ip:{client_ip(request)}", limit=60)
    block_code_guessing(request)
    booking = await _booking_with_deadline_applied(db, code, settings)
    if booking is None:
        count_unknown_code(request)
        return PaymentStatusOut(found=False)
    return PaymentStatusOut(
        found=True,
        booking_code=booking.booking_code,
        status=booking.status,
        payment_method=booking.payment_method,
        payment_status=booking.payment_status,
        payment_expired=payment_expiry.is_payment_expired(booking),
    )


async def _booking_with_deadline_applied(db, code: str, settings):
    """Load by code; cancel it first if its transfer deadline has passed.

    The mail worker sweeps overdue bookings periodically; doing it here too
    keeps the payment page exact to the minute.
    """
    booking = await booking_query.get_booking_by_code(db, code)
    if booking is not None and payment_expiry.is_overdue(booking, settings):
        await payment_expiry.run_payment_expiry(db, settings, booking_id=booking.id)
        await db.refresh(booking)
    return booking


@router.post("/payments/success-url/verify", response_model=SignedSuccessVerifyOut)
async def verify_success_url(
    body: SignedSuccessVerifyIn,
    settings: AppSettings,
) -> SignedSuccessVerifyOut:
    ok = signed_urls.verify_success_token(
        booking_id=body.booking_id,
        expires=body.expires,
        signature=body.signature,
        path_template=success_path_template(settings),
        signing_key=settings.success_url_signing_key,
    )
    return SignedSuccessVerifyOut(
        valid=ok,
        booking_id=body.booking_id if ok else None,
    )


@router.get("/payments/sepay/checkout/{code}", response_model=SepayCheckoutOut)
async def sepay_checkout(
    code: str,
    request: Request,
    db: DbSession,
    settings: AppSettings,
) -> SepayCheckoutOut | JSONResponse:
    rate_limiter.hit(f"payment:ip:{client_ip(request)}", limit=60)
    block_code_guessing(request)
    booking = await _booking_with_deadline_applied(db, code, settings)
    if booking is None:
        count_unknown_code(request)
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    if booking.status == "cancelled":
        if payment_expiry.is_payment_expired(booking):
            raise HTTPException(status.HTTP_410_GONE, detail="Payment expired")
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Booking cancelled")
    if booking.status != "confirmed":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Booking not confirmed")
    if booking.payment_status == "paid":
        url = issue_success_url(settings, booking.id)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"already_paid": True, "success_url": url},
        )
    try:
        info = sepay_svc.checkout_info(booking, settings)
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return SepayCheckoutOut(**info)


@router.get("/payments/sepay/return/{code}")
async def sepay_return(
    code: str,
    request: Request,
    settings: AppSettings,
) -> dict:
    """Poll until paid (IPN lag) then return signed success URL.

    Each attempt uses a fresh DB session so MySQL REPEATABLE READ cannot hide
    a concurrent IPN commit.
    """
    rate_limiter.hit(f"payment:ip:{client_ip(request)}", limit=60)
    block_code_guessing(request)

    booking = None
    payment_status_val = "unpaid"
    booking_id = 0
    booking_code = code

    for attempt in range(5):
        async with AsyncSessionLocal() as session:
            booking = await booking_query.get_booking_by_code(session, code)
            if booking is None:
                count_unknown_code(request)
                raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
            booking_id = int(booking.id)
            booking_code = booking.booking_code
            payment_status_val = booking.payment_status
            if payment_status_val == "paid":
                break
        if attempt < 4:
            await asyncio.sleep(0.5)

    return {
        "booking_code": booking_code,
        "payment_status": payment_status_val,
        # The booking code is also the public transfer memo, so it must not
        # unlock the signed (PII) success page until the booking is paid.
        "success_url": (
            issue_success_url(settings, booking_id)
            if payment_status_val == "paid"
            else None
        ),
    }


@router.post("/payments/sepay/webhook")
async def sepay_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    authorization: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    """my.sepay.vn → Webhooks (Security: API Key). Called by SePay servers."""
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    http_status, body, paid_id = await sepay_svc.handle_sepay_webhook(
        db,
        payload=payload if isinstance(payload, dict) else {},
        authorization=authorization,
        settings=settings,
    )
    if http_status == 200:
        await db.commit()
        if paid_id is not None:
            background_tasks.add_task(bg_mail, paid_id, "payment_success", settings)
    else:
        await db.rollback()
    return JSONResponse(status_code=http_status, content=body)
