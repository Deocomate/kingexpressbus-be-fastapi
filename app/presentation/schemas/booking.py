"""Booking request/response schemas."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PaymentMethod = Literal["cash_on_pickup", "online_banking"]
BookingStatus = Literal["pending", "confirmed", "completed", "cancelled"]


class BookingCreateIn(BaseModel):
    trip_id: int
    booking_date: date
    quantity: int = Field(ge=1)
    customer_name: str
    # At least one contact; online_banking needs a deliverable email.
    # Validated (DNS / libphonenumber) in the route — see contact_validation.
    customer_phone: str | None = None
    customer_email: str | None = None
    dropoff_stop_id: int
    total_price: int
    payment_method: PaymentMethod
    pickup_stop_id: int | None = None
    is_hotel_pickup: bool = False
    hotel_pickup_address: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def require_pickup_or_hotel(self) -> BookingCreateIn:
        if self.is_hotel_pickup:
            if not (self.hotel_pickup_address and self.hotel_pickup_address.strip()):
                raise ValueError("hotel_pickup_address required when is_hotel_pickup")
        elif self.pickup_stop_id is None:
            raise ValueError("pickup_stop_id or is_hotel_pickup required")
        return self


class ExtraTicketIn(BaseModel):
    """Tickets of another cabin type leaving together with the main trip."""

    trip_id: int
    quantity: int = Field(ge=1)


def _extra_quantities(items: list[ExtraTicketIn]) -> dict[int, int]:
    out: dict[int, int] = {}
    for item in items:
        out[item.trip_id] = out.get(item.trip_id, 0) + item.quantity
    return out


class ExtraTicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trip_id: int
    quantity: int
    final_unit_price: int
    bus_name: str


class BookingOut(BaseModel):
    """Full booking — admin or signature-gated public success page."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    booking_code: str
    trip_id: int
    booking_date: date
    trip_start_time: time | None = None
    pickup_time: time | None = None  # be at the pick-up point, see pickup_time.py
    customer_name: str
    customer_email: str | None = None
    customer_phone: str | None = None
    pickup_stop_id: int | None = None
    dropoff_stop_id: int
    # The main ticket type; other types are in extra_tickets.
    quantity: int
    extra_tickets: list[ExtraTicketOut] = []
    base_unit_price: int
    global_surcharge_unit: int
    route_surcharge_unit: int
    final_unit_price: int
    total_surcharge_amount: int
    total_price: int
    surcharge_reason_snapshot: str | None = None
    status: str
    confirmed_at: datetime | None = None
    created_at: datetime | None = None
    payment_method: str
    payment_status: str
    payment_transaction_id: str | None = None
    payment_expires_at: datetime | None = None
    payment_expired: bool = False
    notes: str | None = None
    success_url: str | None = None


class AdminBookingOut(BookingOut):
    """Admin view — adds the cash-collection record (never shown to customers)."""

    route_name: str | None = None
    route_from: str | None = None
    route_to: str | None = None
    bus_name: str | None = None
    pickup_stop_name: str | None = None
    pickup_map_url: str | None = None
    dropoff_stop_name: str | None = None
    paid_amount: int | None = None
    paid_via: str | None = None
    paid_at: datetime | None = None
    payment_note: str | None = None
    staff_note: str | None = None
    contacted_by: str | None = None
    contacted_at: datetime | None = None
    deleted_at: datetime | None = None
    deleted_by: str | None = None
    deleted_from_status: str | None = None

    @field_validator(
        "contacted_at", "deleted_at", "created_at", "confirmed_at", "paid_at"
    )
    @classmethod
    def _naive_utc(cls, value: datetime | None) -> datetime | None:
        # Stored as naive UTC; mark it so browsers show local time.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class BookingEmailOut(BaseModel):
    """One email of a booking. ``pending``: still queued (or waiting to retry)."""

    kind: str
    recipient: str
    status: Literal["pending", "sent", "failed", "skipped"]
    error: str | None = None
    at: datetime

    @field_validator("at")
    @classmethod
    def _naive_utc(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class BookingReceiptOut(BaseModel):
    """Unauthenticated by-code lookup — no customer PII."""

    model_config = ConfigDict(from_attributes=True)

    booking_code: str
    trip_id: int
    booking_date: date
    quantity: int
    total_price: int
    status: str
    payment_method: str
    payment_status: str


class TicketExtraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    quantity: int
    bus_name: str | None = None


class TicketCheckOut(TicketExtraOut):
    """What the QR code on a ticket shows to anyone: no contact details, no
    price, no hotel address, and the passenger name masked."""

    booking_code: str
    status: str
    booking_date: date
    trip_start_time: time | None = None
    pickup_time: time | None = None  # be at the pick-up point, see pickup_time.py
    route_name: str | None = None
    route_from: str | None = None
    route_to: str | None = None
    pickup_stop_name: str | None = None
    dropoff_stop_name: str | None = None
    extra_tickets: list[TicketExtraOut] = []
    passenger: str = ""


class BookingCreateOut(BaseModel):
    success: bool = True
    booking_id: int
    booking_code: str
    success_url: str
    booking: BookingOut


class PriceChangedOut(BaseModel):
    error: Literal["price_changed"] = "price_changed"
    submitted_total: int
    breakdown: dict[str, Any]


class PaymentStatusOut(BaseModel):
    found: bool
    booking_code: str | None = None
    status: str | None = None
    payment_method: str | None = None
    payment_status: str | None = None
    payment_expired: bool = False


class SignedSuccessVerifyIn(BaseModel):
    booking_id: int
    expires: int
    signature: str


class SignedSuccessVerifyOut(BaseModel):
    valid: bool
    booking_id: int | None = None


class SepayCheckoutOut(BaseModel):
    """Bank-transfer instructions (VietQR) for a confirmed online booking."""

    booking_code: str
    amount: int
    bank_name: str
    account_number: str
    account_name: str | None = None
    transfer_content: str
    qr_url: str
    expires_at: datetime | None = None


class BookingAdminUpdateIn(BaseModel):
    """Admin edit — customer, stops, tickets and notes.

    trip_id / booking_date / extra_tickets: left out = unchanged; they can only
    change while the booking is unpaid.

    status/payment_status/confirmed_at/payment_transaction_id are
    intentionally absent: those move only through the confirm/cancel/
    complete/status action endpoints (mail + confirmed_at + refund-note side
    effects). Price is server-recomputed, never accepted here.
    """

    customer_name: str
    # At least one contact; validated in the route (contact_validation).
    customer_phone: str | None = None
    customer_email: str | None = None
    dropoff_stop_id: int
    pickup_stop_id: int | None = None
    quantity: int = Field(ge=1)
    notes: str | None = None
    hotel_pickup_address: str | None = None
    trip_id: int | None = None
    booking_date: date | None = None
    extra_tickets: list[ExtraTicketIn] | None = None
    # The new trip is closed on this date and staff chose it anyway.
    allow_blocked: bool = False
    # Email the customer the new trip and price (confirmed bookings only).
    send_email: bool = False

    @property
    def extra_quantities(self) -> dict[int, int] | None:
        return None if self.extra_tickets is None else _extra_quantities(self.extra_tickets)


class BookingStatusUpdateIn(BaseModel):
    status: BookingStatus
    notes: str | None = None


# partner_office: another office collected it on our behalf; we do not hold the money.
PaidVia = Literal["cash", "bank_transfer", "partner_office"]


class BookingPaymentUpdateIn(BaseModel):
    """Admin records whether money was collected, how, and how much.

    ``paid_amount`` defaults to the booking total when marking paid; it may be
    lower than the total (discount at the counter) or higher (customer
    upgraded on the spot, e.g. one double cabin -> two single cabins).
    """

    payment_status: Literal["paid", "unpaid"]
    paid_amount: int | None = Field(default=None, ge=0)
    paid_via: PaidVia | None = None
    payment_note: str | None = Field(default=None, max_length=255)


class AdminBookingCreateIn(BookingCreateIn):
    """Manual create. ``issue_ticket``: quick ticket for a WhatsApp/phone
    customer — confirmed straight away, no email (staff send the ticket).
    """

    issue_ticket: bool = False
    # The trip is closed on this date and staff chose to sell it anyway.
    allow_blocked: bool = False
    # Money already collected; only with issue_ticket.
    payment: BookingPaymentUpdateIn | None = None
    extra_tickets: list[ExtraTicketIn] = []

    @property
    def extra_quantities(self) -> dict[int, int]:
        return _extra_quantities(self.extra_tickets)

    @model_validator(mode="after")
    def payment_needs_issue_ticket(self) -> AdminBookingCreateIn:
        if self.payment is not None and not self.issue_ticket:
            raise ValueError("payment requires issue_ticket")
        return self


class BookingStaffNoteIn(BaseModel):
    """Admin follow-up. Only the fields sent are changed.

    ``contacted_by`` set → stamped "contacted now by <name>"; ``null`` → cleared.
    """

    staff_note: str | None = Field(default=None, max_length=1000)
    contacted_by: str | None = Field(default=None, max_length=64)


class BookingRestoreIn(BaseModel):
    """Bring a cancelled booking back as held (confirmed, unpaid).

    ``transfer``: wait for the bank transfer with a fresh deadline;
    ``cash``: switch to pay at the office / on board, no deadline.
    """

    mode: Literal["transfer", "cash"] = "transfer"
    send_email: bool = True


class BookingTrashIn(BaseModel):
    """Move bookings (e.g. duplicates) to the trash."""

    ids: list[int] = Field(min_length=1, max_length=100)
    deleted_by: str | None = Field(default=None, max_length=64)


class BookingTrashOut(BaseModel):
    success: bool
    count: int


class BookingCancelIn(BaseModel):
    reason: str | None = None


class BookingActionOut(BaseModel):
    success: bool
    message: str
    booking: AdminBookingOut | None = None
