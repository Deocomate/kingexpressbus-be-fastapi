"""A device signed in to the admin: a browser, the Android app or the bridge."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base


class AdminDevice(Base):
    __tablename__ = "admin_devices"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # "web" (token in the cookie) or "app" (bearer token).
    kind: Mapped[str] = mapped_column(String(16), server_default="app")
    # SHA-256 of the token; the token itself only lives on the device.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # Empty: no fixed end, only the idle limit applies.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    ip: Mapped[str | None] = mapped_column(String(45))
    # Last known location. Empty only for sign-ins older than this rule.
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6, asdecimal=False))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6, asdecimal=False))
    accuracy_m: Mapped[int | None] = mapped_column(Integer)
    located_at: Mapped[datetime | None] = mapped_column(DateTime)
