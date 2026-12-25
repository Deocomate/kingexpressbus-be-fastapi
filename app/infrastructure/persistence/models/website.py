"""Website profile and menu models."""


from sqlalchemy import BigInteger, Boolean, Integer, String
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
    whatsapp_2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Set by staff: online | offline (still shown) | hidden (not shown).
    whatsapp_status: Mapped[str] = mapped_column(
        String(16), default="online", server_default="online"
    )
    whatsapp_2_status: Mapped[str] = mapped_column(
        String(16), default="online", server_default="online"
    )
    address: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    facebook_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    zalo_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    map_embedded: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)
    policy_content: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)
    introduction_content: Mapped[str | None] = mapped_column(LONGTEXT, nullable=True)

    @property
    def visible_whatsapp(self) -> str | None:
        return self.whatsapp if self.whatsapp_status != "hidden" else None

    @property
    def visible_whatsapp_2(self) -> str | None:
        return self.whatsapp_2 if self.whatsapp_2_status != "hidden" else None


class Menu(Base, TimestampMixin):
    __tablename__ = "menus"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    type: Mapped[str] = mapped_column(String(64), default="custom_link")
    related_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
