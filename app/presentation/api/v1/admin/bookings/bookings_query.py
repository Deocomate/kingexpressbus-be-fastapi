"""Admin booking list/counts/detail (read-only)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, status

from app.application.booking import booking_admin_query as booking_query
from app.application.booking import booking_mail_history, payment_expiry
from app.core.deps import AppSettings, DbSession
from app.presentation.api.v1.admin.bookings._shared import booking_out
from app.presentation.api.v1.admin.deps import AdminUser
from app.presentation.schemas.admin_common import Paginated
from app.presentation.schemas.booking import AdminBookingOut, BookingEmailOut

router = APIRouter(prefix="/admin/bookings", tags=["admin-bookings"])


@router.get("", response_model=Paginated[AdminBookingOut])
async def admin_list_bookings(
    db: DbSession,
    _admin: AdminUser,
    settings: AppSettings,
    page: int = 1,
    page_size: int = 25,
    status: str | None = None,
    q: str | None = None,
    upcoming: bool = False,
    route_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    trash: bool = False,
) -> Paginated[AdminBookingOut]:
    """`upcoming=true` filters to
    next 10 pending/confirmed bookings ordered by departure (status/q/page ignored).
    """
    if upcoming:
        page, page_size = 1, 10
    items, total = await booking_query.list_bookings_admin(
        db,
        page=page,
        page_size=page_size,
        status_filter=status,
        q=q,
        upcoming=upcoming,
        route_id=route_id,
        date_from=date_from,
        date_to=date_to,
        created_from=created_from,
        created_to=created_to,
        trash=trash,
    )
    await booking_query.attach_trip_details(db, items)
    payment_expiry.attach_payment_state(items, settings)
    return Paginated(
        items=[booking_out(b) for b in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/counts", response_model=dict[str, int])
async def admin_booking_counts(
    db: DbSession,
    _admin: AdminUser,
    route_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
) -> dict[str, int]:
    return await booking_query.count_bookings_by_status(
        db,
        route_id=route_id,
        date_from=date_from,
        date_to=date_to,
        created_from=created_from,
        created_to=created_to,
    )


@router.get("/{booking_id}", response_model=AdminBookingOut)
async def admin_get_booking(
    booking_id: int,
    db: DbSession,
    _admin: AdminUser,
    settings: AppSettings,
) -> AdminBookingOut:
    booking = await booking_query.get_booking_by_id(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    await booking_query.attach_trip_details(db, [booking])
    payment_expiry.attach_payment_state([booking], settings)
    return booking_out(booking)


@router.get("/{booking_id}/emails", response_model=list[BookingEmailOut])
async def admin_booking_emails(
    booking_id: int,
    db: DbSession,
    _admin: AdminUser,
) -> list[BookingEmailOut]:
    if await booking_query.get_booking_by_id(db, booking_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Booking not found")
    rows = await booking_mail_history.list_booking_emails(db, booking_id)
    return [BookingEmailOut(**row) for row in rows]
