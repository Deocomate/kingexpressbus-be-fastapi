"""Tickets of another type inside one booking."""

from sqlalchemy import BigInteger, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base, TimestampMixin


class BookingExtraTicket(Base, TimestampMixin):
    """E.g. 1 single cabin on top of the 2 double cabins in ``Booking.quantity``.

    Each cabin type is its own trip (own price and seats), so an extra ticket
    points at the trip of its type. ``Booking.trip_id`` / ``quantity`` stay the
    main type; ``Booking.total_price`` covers everything.
    """

    __tablename__ = "booking_extra_tickets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bookings.id", ondelete="CASCADE"), index=True
    )
    trip_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trips.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[int] = mapped_column(Integer)
    base_unit_price: Mapped[int] = mapped_column(BigInteger, default=0)
    surcharge_unit: Mapped[int] = mapped_column(BigInteger, default=0)
    final_unit_price: Mapped[int] = mapped_column(BigInteger, default=0)
    # Name and model of the bus when it was booked, for tickets and emails.
    bus_name: Mapped[str] = mapped_column(String(1000))
    bus_model_name: Mapped[str | None] = mapped_column(String(1000), nullable=True)
