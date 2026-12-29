"""Admin booking create (manual/phone) + field edit."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException, status

from app.application.booking import (
    booking_creation,
    booking_edit,
    booking_payment,
    booking_status,
)
from app.application.booking import booking_admin_query as booking_query
from app.application.booking.booking_shared import BookingError, PriceChangedError
from app.core.contact_validation import ContactError, validate_booking_contact
from app.core.deps import AppSettings, DbSession
from app.presentation.api.v1.admin.bookings._shared import bg_mail, booking_out
from app.presentation.api.v1.admin.deps import AdminUser, SameOrigin
from app.presentation.schemas.booking import (
    AdminBookingCreateIn,
    AdminBookingOut,
    BookingAdminUpdateIn,
)

router = APIRouter(prefix="/admin/bookings", tags=["admin-bookings"])


async def _validated_contact(
    settings: AppSettings,
    *,
    email: str | None,
    phone: str | None,
    require_email: bool,
) -> tuple[str | None, str | None]:
    """Same contact rules as the public funnel (deliverable email / WhatsApp)."""
    try:
        return await validate_booking_contact(
            email=email,
            phone=phone,
            require_email=require_email,
            check_deliverability=settings.email_deliverability_check,
        )
    except ContactError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.as_detail()
        ) from exc


@router.post("", response_model=AdminBookingOut, status_code=status.HTTP_201_CREATED)
async def admin_create_booking(
    body: AdminBookingCreateIn,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> AdminBookingOut:
    """Manual booking create for ops taking a booking by phone.

    Reuses the exact same server-authoritative pricing path as the public
    client funnel (app/presentation/api/v1/bookings/booking_routes.py create_booking) —
    no separate admin pricing logic to keep in sync.

    ``issue_ticket`` also confirms it (and records the payment, if any) in the
    same transaction and sends no email.
    """
    customer_email, customer_phone = await _validated_contact(
        settings,
        email=body.customer_email,
        phone=body.customer_phone,
        require_email=body.payment_method == "online_banking",
    )
    try:
        booking = await booking_creation.create_booking(
            db,
            trip_id=body.trip_id,
            booking_date=body.booking_date,
            quantity=body.quantity,
            customer_name=body.customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            dropoff_stop_id=body.dropoff_stop_id,
            total_price=body.total_price,
            payment_method=body.payment_method,
            pickup_stop_id=body.pickup_stop_id,
            is_hotel_pickup=body.is_hotel_pickup,
            hotel_pickup_address=body.hotel_pickup_address,
            notes_text=body.notes,
            extra_tickets=body.extra_quantities,
            allow_blocked=body.allow_blocked,
            allow_departed=True,
        )
        if body.issue_ticket:
            await booking_status.update_booking_status(
                db, booking.id, "confirmed", settings=settings
            )
            if body.payment is not None:
                await booking_payment.update_booking_payment(
                    db, booking.id, **body.payment.model_dump()
                )
        await db.commit()
        await db.refresh(booking)
    except PriceChangedError as exc:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"message": "price_changed", "server_total": exc.server_total},
        ) from exc
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc

    if not body.issue_ticket:
        background_tasks.add_task(bg_mail, booking.id, "confirmation", settings)
    # Trip and stop names: the ticket is printed from this response.
    await booking_query.attach_trip_details(db, [booking])
    return booking_out(booking)


@router.put("/{booking_id}", response_model=AdminBookingOut)
async def admin_update_booking(
    booking_id: int,
    body: BookingAdminUpdateIn,
    background_tasks: BackgroundTasks,
    db: DbSession,
    settings: AppSettings,
    _admin: AdminUser,
    _origin: SameOrigin,
) -> AdminBookingOut:
    customer_email, customer_phone = await _validated_contact(
        settings,
        email=body.customer_email,
        phone=body.customer_phone,
        require_email=False,
    )
    try:
        booking = await booking_edit.update_booking_fields(
            db,
            booking_id,
            customer_name=body.customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            pickup_stop_id=body.pickup_stop_id,
            dropoff_stop_id=body.dropoff_stop_id,
            quantity=body.quantity,
            notes_text=body.notes,
            hotel_pickup_address=body.hotel_pickup_address,
            trip_id=body.trip_id,
            booking_date=body.booking_date,
            extra_tickets=body.extra_quantities,
            allow_blocked=body.allow_blocked,
        )
        await db.commit()
        await db.refresh(booking)
    except BookingError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.message) from exc
    if body.send_email and booking.status == "confirmed" and booking.customer_email:
        awaiting = booking.payment_method == "online_banking" and booking.payment_status != "paid"
        kind = "payment_request" if awaiting else "approval"
        background_tasks.add_task(bg_mail, booking.id, kind, settings)
    return booking_out(booking)
