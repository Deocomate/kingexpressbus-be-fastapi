"""Booking mail content (detail lookup + rendering) — failures must not roll back bookings."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.booking import payment_expiry
from app.application.booking.booking_notes import extract_hotel_pickup_address
from app.application.booking.booking_shared import _utcnow
from app.application.booking.pickup_time import pickup_time
from app.core.config import Settings
from app.infrastructure.mail import mail_queue
from app.infrastructure.mail.mail_formatters import (
    absolute_url,
    booking_mail_recipients,
    customer_display,
    format_booking_date,
    format_pickup_info,
    format_vnd,
    payment_method_label,
    quantity_label,
    ticket_type,
)
from app.infrastructure.mail.mail_sender import MailSender, get_mail_sender
from app.infrastructure.mail.mail_templates import render_booking_mail
from app.infrastructure.payments import sepay as sepay_svc
from app.infrastructure.persistence.models import (
    Booking,
    Bus,
    Province,
    Route,
    Stop,
    Trip,
    WebProfile,
)

logger = logging.getLogger(__name__)


def _copyright_year(settings: Settings) -> int:
    try:
        return datetime.now(ZoneInfo(settings.app_timezone)).year
    except Exception:
        return datetime.now().year


def _ticket_types(booking: Booking, model_name: str | None, bus_name: str | None) -> str:
    """"VIP Cabin Double 22", or "2 × … + 1 × …" when the booking mixes types."""
    main = ticket_type(model_name, bus_name)
    if not booking.extra_tickets:
        return main
    parts = [(booking.quantity, main)] + [
        (e.quantity, ticket_type(e.bus_model_name, e.bus_name)) for e in booking.extra_tickets
    ]
    return " + ".join(f"{count} × {name}" for count, name in parts)


async def prepare_mail_details(
    db: AsyncSession,
    booking_id: int,
    settings: Settings,
) -> dict[str, Any] | None:
    row = (
        await db.execute(
            select(
                Booking,
                Route.name.label("route_name"),
                Trip.start_time,
                Route.province_start_id,
                Route.province_end_id,
                Bus.name.label("bus_name"),
                Bus.model_name.label("bus_model_name"),
                Stop.name.label("dropoff_name"),
                Stop.address.label("dropoff_address"),
            )
            .select_from(Booking)
            .join(Trip, Booking.trip_id == Trip.id)
            .join(Bus, Trip.bus_id == Bus.id)
            .join(Route, Trip.route_id == Route.id)
            .join(Stop, Booking.dropoff_stop_id == Stop.id)
            .where(Booking.id == booking_id)
        )
    ).one_or_none()
    if row is None:
        return None

    booking: Booking = row[0]
    pickup_name = None
    pickup_address = None
    if booking.pickup_stop_id:
        pickup = await db.get(Stop, booking.pickup_stop_id)
        if pickup:
            pickup_name = pickup.name
            pickup_address = pickup.address

    profile = (
        await db.execute(
            select(WebProfile).where(WebProfile.is_default.is_(True)).limit(1)
        )
    ).scalar_one_or_none()

    hotel = extract_hotel_pickup_address(booking.notes)
    pickup_info = format_pickup_info(
        pickup_stop_id=booking.pickup_stop_id,
        pickup_name=pickup_name,
        pickup_address=pickup_address,
        hotel_address=hotel,
    )

    payment_url = (
        f"{settings.frontend_base_url.rstrip('/')}"
        f"/dat-ve/chuyen-huong-sepay/{booking.booking_code}"
    )

    transfer: dict[str, Any] = {}
    if booking.payment_method == "online_banking" and settings.sepay_enabled:
        content = sepay_svc.transfer_content(booking.booking_code, settings)
        transfer = {
            "bank_name": settings.sepay_bank_name.strip(),
            "bank_account": settings.sepay_bank_account.strip(),
            "bank_account_name": settings.sepay_account_name.strip(),
            "transfer_content": content,
            "qr_url": sepay_svc.qr_image_url(
                amount=int(booking.total_price), content=content, settings=settings
            ),
        }

    deadline = payment_expiry.as_utc(payment_expiry.payment_deadline(booking, settings))
    deadline_display = ""
    deadline_time = ""
    if deadline is not None:
        try:
            local = deadline.astimezone(ZoneInfo(settings.app_timezone))
        except Exception:
            local = deadline
        deadline_display = local.strftime("%H:%M %d/%m/%Y")
        deadline_time = local.strftime("%H:%M")
    window = payment_expiry.payment_window(booking, settings)
    time_left = None
    if deadline is not None:
        time_left = max(deadline.replace(tzinfo=None) - _utcnow(), timedelta(0))

    cities = {
        i: n
        for i, n in await db.execute(
            select(Province.id, Province.name).where(
                Province.id.in_([row.province_start_id, row.province_end_id])
            )
        )
    }
    meet_at = pickup_time(
        row.start_time,
        cities.get(row.province_start_id),
        cities.get(row.province_end_id),
        pickup_name,
    )

    website_url = settings.frontend_base_url.rstrip("/")
    logo_raw = profile.logo_url if profile else None
    name = booking.customer_name
    phone = booking.customer_phone

    return {
        "booking_id": booking.id,
        "booking_code": booking.booking_code,
        "customer_name": name,
        "customer_email": booking.customer_email,
        "customer_phone": phone,
        "customer_display": customer_display(name, phone),
        "booking_date": booking.booking_date.isoformat(),
        "booking_date_display": format_booking_date(booking.booking_date),
        "quantity": booking.ticket_count,
        "quantity_label": quantity_label(booking.ticket_count),
        "total_price": booking.total_price,
        "total_price_display": format_vnd(booking.total_price),
        "status": booking.status,
        "payment_method": booking.payment_method,
        "payment_method_label": payment_method_label(
            booking.paid_via or booking.payment_method
        ),
        "payment_status": booking.payment_status,
        # Only when it differs from the total (discount, extra charge).
        "paid_amount_display": (
            format_vnd(booking.paid_amount)
            if booking.payment_status == "paid"
            and booking.paid_amount is not None
            and booking.paid_amount != booking.total_price
            else ""
        ),
        "route_name": row.route_name,
        "start_time": str(row.start_time)[:5] if row.start_time else "",
        "pickup_time": str(meet_at)[:5] if meet_at else "",
        "bus_name": row.bus_name,
        "bus_model_name": row.bus_model_name,
        "ticket_type": _ticket_types(booking, row.bus_model_name, row.bus_name),
        "pickup_info": pickup_info,
        "dropoff_info": f"{row.dropoff_name} - {row.dropoff_address or ''}".rstrip(" -"),
        "web_title": (profile.title if profile else None) or settings.app_name,
        "web_phone": (profile.hotline or profile.phone) if profile else "",
        "web_email": profile.email if profile else "",
        "web_address": profile.address if profile else "",
        "zalo_url": profile.zalo_url if profile else "",
        "web_whatsapp": (
            (profile.visible_whatsapp or profile.visible_whatsapp_2) if profile else ""
        ),
        "logo_url": absolute_url(logo_raw, website_url),
        "website_url": website_url,
        "copyright_year": _copyright_year(settings),
        "payment_url": payment_url,
        "bank_name": transfer.get("bank_name", ""),
        "bank_account": transfer.get("bank_account", ""),
        "bank_account_name": transfer.get("bank_account_name", ""),
        "transfer_content": transfer.get("transfer_content", ""),
        "qr_url": transfer.get("qr_url", ""),
        "payment_timeout_minutes": settings.sepay_payment_timeout_minutes,
        "payment_deadline_display": deadline_display,
        "payment_deadline_time": deadline_time,
        "payment_window_display": (
            payment_expiry.format_duration(window) if window is not None else ""
        ),
        "payment_window_display_en": (
            payment_expiry.format_duration(window, "en") if window is not None else ""
        ),
        "payment_time_left_display": (
            payment_expiry.format_duration(time_left) if time_left is not None else ""
        ),
        "payment_time_left_display_en": (
            payment_expiry.format_duration(time_left, "en") if time_left is not None else ""
        ),
        "cancel_reason": None,
    }


async def send_booking_mail(
    *,
    kind: str,
    details: dict[str, Any],
    settings: Settings,
    sender: MailSender | None = None,
) -> bool:
    """Send immediately via transport (tests / direct use). Prefer queue_booking_mail."""
    recipients = _recipients(details, settings)
    if not recipients:
        logger.error("Cannot send booking mail: missing customer email")
        return False
    try:
        mailer = sender or get_mail_sender(settings)
        subject, html = render_booking_mail(kind, details)
        await mailer.send(to=recipients, subject=subject, html=html)
        return True
    except Exception:
        logger.exception(
            "Error while sending booking %s email",
            kind,
            extra={"booking_id": details.get("booking_id")},
        )
        return False


async def queue_booking_mail(
    db: AsyncSession,
    *,
    booking_id: int,
    kind: str,
    settings: Settings,
    cancel_reason: str | None = None,
    sender: MailSender | None = None,
) -> bool:
    """Prepare, enqueue to mail_jobs, optionally process inline."""
    details = await prepare_mail_details(db, booking_id, settings)
    if not details:
        logger.error("Cannot prepare booking mail data: %s", booking_id)
        return False
    if cancel_reason:
        details["cancel_reason"] = cancel_reason

    recipients = _recipients(details, settings)
    if not recipients:
        logger.error("Cannot send booking mail: missing customer email")
        return False

    try:
        subject, html = render_booking_mail(kind, details)
        await mail_queue.enqueue_mail_job(
            db,
            to=recipients,
            subject=subject,
            html=html,
            booking_id=int(details.get("booking_id") or booking_id),
            kind=kind,
        )
        if settings.mail_queue_inline:
            await mail_queue.process_one_available(
                db, settings=settings, sender=sender
            )
        return True
    except Exception:
        logger.exception(
            "Error while queueing booking %s email",
            kind,
            extra={"booking_id": booking_id},
        )
        return False


def _recipients(details: dict[str, Any], settings: Settings) -> list[str] | None:
    return booking_mail_recipients(
        details.get("customer_email"),
        admin_email=settings.admin_notify_email,
        profile_email=details.get("web_email"),
        mail_from=settings.mail_from,
    )
