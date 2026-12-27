"""Admin booking actions: confirm / complete / cancel / restore / trash / status / payment / staff note."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException, status

from app.application.booking import booking_admin_query as booking_query
from app.application.booking import (
    booking_cancel,
    booking_payment,
    booking_restore,
    booking_staff_note,
    booking_status,
    booking_trash,
)
from app.application.booking import payment_expiry
from app.application.booking.booking_shared import BookingError
from app.core.deps import AppSettings, DbSession
from app.infrastructure.mail import mail as mail_svc
from app.presentation.api.v1.admin.bookings._shared import bg_mail, booking_out
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.admin_common import MessageOut
from app.presentation.schemas.booking import (
    BookingActionOut,
    BookingCancelIn,
    BookingPaymentUpdateIn,
    BookingRestoreIn,
    BookingStaffNoteIn,
    BookingStatusUpdateIn,
    BookingTrashIn,
    BookingTrashOut,
)

router = APIRouter(prefix="/admin/bookings", tags=["admin-bookings"])


@router.post("/{booking_id}/confirm", response_model=BookingActionOut)
async def admin_confirm(
    booking_id: int,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    booking = await booking_query.get_booking_by_id(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    if booking.status != "pending":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only pending bookings can be confirmed",
        )
    try:
        result = await booking_status.update_booking_status(
            db, booking_id, "confirmed", settings=settings, only_from="pending"
        )
        await db.commit()
        await db.refresh(result.booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    if result.email_action:
        background_tasks.add_task(bg_mail, booking_id, result.email_action, settings)
    return BookingActionOut(
        success=True,
        message="Booking confirmed",
        booking=booking_out(result.booking),
    )


@router.post("/{booking_id}/complete", response_model=BookingActionOut)
async def admin_complete(
    booking_id: int,
    db: DbSession,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    booking = await booking_query.get_booking_by_id(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    if booking.status != "confirmed":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only confirmed bookings can be completed",
        )
    try:
        result = await booking_status.update_booking_status(
            db, booking_id, "completed", only_from="confirmed"
        )
        await db.commit()
        await db.refresh(result.booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc
    return BookingActionOut(
        success=True,
        message="Booking completed",
        booking=booking_out(result.booking),
    )


@router.post("/{booking_id}/cancel", response_model=BookingActionOut)
async def admin_cancel(
    booking_id: int,
    body: BookingCancelIn,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    booking = await booking_query.get_booking_by_id(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    if booking.status in ("cancelled", "completed"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot cancel a completed or already cancelled booking",
        )
    try:
        result = await booking_cancel.cancel_booking(
            db,
            booking_id,
            reason=body.reason,
            admin_user_id=admin.id,
        )
        await db.commit()
        await db.refresh(result.booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    background_tasks.add_task(
        bg_mail, booking_id, "cancellation", settings, body.reason
    )
    return BookingActionOut(
        success=True,
        message="Booking cancelled",
        booking=booking_out(result.booking),
    )


@router.patch("/{booking_id}/status", response_model=BookingActionOut)
async def admin_update_status(
    booking_id: int,
    body: BookingStatusUpdateIn,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    try:
        result = await booking_status.update_booking_status(
            db, booking_id, body.status, notes_text=body.notes
        )
        await db.commit()
        await db.refresh(result.booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    if result.email_action:
        background_tasks.add_task(
            bg_mail,
            booking_id,
            result.email_action,
            settings,
            result.cancel_reason,
        )
    return BookingActionOut(
        success=True,
        message="Status updated",
        booking=booking_out(result.booking),
    )


@router.patch("/{booking_id}/payment", response_model=BookingActionOut)
async def admin_update_payment(
    booking_id: int,
    body: BookingPaymentUpdateIn,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    """Record collection: paid/unpaid, actual amount (discounts), cash vs transfer."""
    try:
        booking = await booking_payment.update_booking_payment(
            db,
            booking_id,
            payment_status=body.payment_status,
            paid_amount=body.paid_amount,
            paid_via=body.paid_via,
            payment_note=body.payment_note,
        )
        await db.commit()
        await db.refresh(booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    await booking_query.attach_trip_details(db, [booking])
    payment_expiry.attach_payment_state([booking], settings)
    return BookingActionOut(
        success=True,
        message="Payment updated",
        booking=booking_out(booking),
    )


@router.post("/{booking_id}/payment-email", response_model=MessageOut)
async def admin_send_payment_email(
    booking_id: int,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> MessageOut:
    """Email the customer that their payment was received (admin opts in)."""
    booking = await booking_query.get_booking_by_id(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Không tìm thấy vé.")
    blocker = booking_payment.paid_mail_blocker(booking)
    if blocker:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=blocker)
    queued = await mail_svc.queue_booking_mail(
        db, booking_id=booking_id, kind="payment_success", settings=settings
    )
    if not queued:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail="Không gửi được email. Vui lòng thử lại."
        )
    return MessageOut(message="Payment email queued")


@router.patch("/{booking_id}/staff-note", response_model=BookingActionOut)
async def admin_update_staff_note(
    booking_id: int,
    body: BookingStaffNoteIn,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    """Internal follow-up: "<name> đã liên hệ" stamp and a free-text note."""
    try:
        booking = await booking_staff_note.update_staff_note(
            db, booking_id, **body.model_dump(exclude_unset=True)
        )
        await db.commit()
        await db.refresh(booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    await booking_query.attach_trip_details(db, [booking])
    payment_expiry.attach_payment_state([booking], settings)
    return BookingActionOut(
        success=True,
        message="Staff note updated",
        booking=booking_out(booking),
    )


@router.post("/{booking_id}/restore", response_model=BookingActionOut)
async def admin_restore(
    booking_id: int,
    body: BookingRestoreIn,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    """Cancelled → held again (e.g. the customer replied after the deadline)."""
    try:
        result = await booking_restore.restore_booking(
            db, booking_id, mode=body.mode, settings=settings
        )
        await db.commit()
        await db.refresh(result.booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    if body.send_email and result.email_action:
        background_tasks.add_task(bg_mail, booking_id, result.email_action, settings)
    await booking_query.attach_trip_details(db, [result.booking])
    payment_expiry.attach_payment_state([result.booking], settings)
    return BookingActionOut(
        success=True,
        message="Booking restored",
        booking=booking_out(result.booking),
    )


@router.post("/trash", response_model=BookingTrashOut)
async def admin_trash_bookings(
    body: BookingTrashIn,
    db: DbSession,
    admin: AdminUser,
    _origin: SameOrigin,
) -> BookingTrashOut:
    """Move bookings (e.g. duplicates) to the trash. No email is sent."""
    count = await booking_trash.trash_bookings(
        db, body.ids, deleted_by=body.deleted_by or admin.name
    )
    await db.commit()
    return BookingTrashOut(success=True, count=count)


@router.post("/{booking_id}/untrash", response_model=BookingActionOut)
async def admin_untrash_booking(
    booking_id: int,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> BookingActionOut:
    """Take a booking out of the trash, back to the status it had."""
    try:
        booking = await booking_trash.untrash_booking(db, booking_id, settings=settings)
        await db.commit()
        await db.refresh(booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    await booking_query.attach_trip_details(db, [booking])
    payment_expiry.attach_payment_state([booking], settings)
    return BookingActionOut(
        success=True,
        message="Booking restored from trash",
        booking=booking_out(booking),
    )
