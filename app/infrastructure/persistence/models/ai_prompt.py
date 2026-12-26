"""Staff-written rules added to the copy-paste AI prompt."""

from sqlalchemy import BigInteger, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.persistence.base import Base, TimestampMixin


class AiPromptSettings(Base, TimestampMixin):
    """Single row (id=1), edited from the admin page."""

    __tablename__ = "ai_prompt_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    house_rules: Mapped[str] = mapped_column(Text, default="")
