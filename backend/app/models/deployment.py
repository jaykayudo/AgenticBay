"""The deployment guard row (D-59)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, SmallInteger, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DeploymentMeta(Base):
    """The single row recording which network mode this database belongs to."""

    __tablename__ = "deployment_meta"
    __table_args__ = (CheckConstraint("id = 1", name="ck_deployment_meta_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    network_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
