"""Newsletter subscribers (FE-01, D-69): double opt-in, separate from user accounts."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, Uuid, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class NewsletterStatus(enum.StrEnum):
    """PENDING until the confirm link is used; UNSUBSCRIBED keeps the row for the record."""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    UNSUBSCRIBED = "UNSUBSCRIBED"


class NewsletterSubscriber(Base):
    """One email address on the newsletter list."""

    __tablename__ = "newsletter_subscribers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Lower-case and trimmed
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    status: Mapped[NewsletterStatus] = mapped_column(
        SAEnum(NewsletterStatus, name="newsletter_status", create_type=True),
        nullable=False,
        default=NewsletterStatus.PENDING,
    )
    # SHA-256 of the current confirm token (replaced on every confirm email; cleared on use)
    confirm_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    # SHA-256 of the unsubscribe token (stable: derived from the id, so every email's link works)
    unsubscribe_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Where the sign-up came from: "home", "footer", …
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="home")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
