"""Website profile and menu models."""


from sqlalchemy import BigInteger, Boolean, Integer, String, false
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base, TimestampMixin


class WebProfile(Base, TimestampMixin):
    __tablename__ = "web_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    profile_name: Mapped[str] = mapped_column(String(255))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    online_payment_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    favicon_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hotline: Mapped[str | None] = mapped_column(String(64), nullable=True)
    whatsapp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Shown next to the first number only while the switch is on.
    whatsapp_2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    whatsapp_2_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    address: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    facebook_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    zalo_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    map_embedded: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)
    policy_content: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)
    introduction_content: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)


class Menu(Base, TimestampMixin):
    __tablename__ = "menus"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    type: Mapped[str] = mapped_column(String(64), default="custom_link")
    related_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
