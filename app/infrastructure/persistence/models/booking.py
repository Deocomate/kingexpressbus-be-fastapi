"""Booking model."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.mysql import JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.persistence.base import Base, TimestampMixin
from app.infrastructure.persistence.models.booking_extra_ticket import BookingExtraTicket


class Booking(Base, TimestampMixin):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    booking_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    trip_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trips.id", ondelete="CASCADE")
    )
    booking_date: Mapped[date] = mapped_column(Date)
    customer_name: Mapped[str] = mapped_column(String(255))
    customer_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pickup_stop_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("stops.id", ondelete="SET NULL"), nullable=True
    )
    dropoff_stop_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stops.id", ondelete="CASCADE")
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    base_unit_price: Mapped[int] = mapped_column(BigInteger, default=0)
    global_surcharge_unit: Mapped[int] = mapped_column(BigInteger, default=0)
    route_surcharge_unit: Mapped[int] = mapped_column(BigInteger, default=0)
    final_unit_price: Mapped[int] = mapped_column(BigInteger, default=0)
    total_surcharge_amount: Mapped[int] = mapped_column(BigInteger, default=0)
    total_price: Mapped[int] = mapped_column(BigInteger, default=0)
    surcharge_reason_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_method: Mapped[str] = mapped_column(String(64), default="cash_on_pickup")
    payment_status: Mapped[str] = mapped_column(String(32), default="unpaid")
    payment_transaction_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    payment_log: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    # Actual money collected (may differ from total_price after a discount),
    # how it was collected (cash at the office / bank transfer /
    # partner_office: another office collected it for us) and when.
    paid_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    paid_via: Mapped[str | None] = mapped_column(String(32), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Bank-transfer deadline, fixed at confirmation (see payment_expiry), and
    # when the "pay soon" reminder email went out.
    payment_deadline_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    # Admin-only follow-up: who contacted the customer, when, and a note.
    staff_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    contacted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Trash: set when an admin deletes the booking (status is also set to
    # cancelled; restore returns to deleted_from_status).
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    deleted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deleted_from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Other ticket types in the same booking; `quantity` is the main type only.
    extra_tickets: Mapped[list[BookingExtraTicket]] = relationship(
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by=BookingExtraTicket.id,
        passive_deletes=True,
    )

    @property
    def ticket_count(self) -> int:
        """Tickets of every type."""
        return self.quantity + sum(e.quantity for e in self.extra_tickets)
