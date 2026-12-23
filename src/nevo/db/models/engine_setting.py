"""Numbers the engine reads that can move without a deploy.

A row is never changed: moving a number adds one, and the newest row for a
key is the one in force, so what was in force on any day stays on record.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Identity, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class EngineSetting(Base):
    __tablename__ = "engine_settings"
    __table_args__ = (Index("ix_engine_settings_key_id", "key", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    #: Why it was moved, in the words of whoever moved it.
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
