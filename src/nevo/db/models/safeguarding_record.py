"""What a child on /me wrote when they may be at risk, and who has read it.

Lydia, 29 December 2026: kept apart from the main database for twelve months,
openable only by the named reviewers, with every opening logged. So nothing
here names the child or holds a readable word they wrote. The words are sealed
and moved to private storage (nevo.safety.records); this is the index to them,
the log, and the record of who was alerted.

Nothing points at the child's account, on purpose: the record outlives it.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _reviewer(*, nullable: bool = False) -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid,
        ForeignKey("safeguarding_reviewers.id", ondelete="SET NULL" if nullable else "CASCADE"),
        nullable=nullable,
    )


class SafeguardingRecord(Base):
    __tablename__ = "safeguarding_records"

    id: Mapped[uuid.UUID] = _id()
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    #: harm, self_harm, or distress from a child who wrote of harm before.
    concern: Mapped[str] = mapped_column(String(20), nullable=False)
    #: Encrypted, and only until it reaches storage, normally within a minute.
    sealed: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    stored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SafeguardingReviewer(Base):
    __tablename__ = "safeguarding_reviewers"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()


class SafeguardingOpening(Base):
    """One reading of one record. The name stays if the reviewer is removed."""

    __tablename__ = "safeguarding_openings"

    id: Mapped[uuid.UUID] = _id()
    record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("safeguarding_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reviewer_id: Mapped[uuid.UUID | None] = _reviewer(nullable=True)
    reviewer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    opened_at: Mapped[datetime] = _now()


class SafeguardingAlert(Base):
    """That one reviewer was reached about one record, by one channel, in one round."""

    __tablename__ = "safeguarding_alerts"
    __table_args__ = (
        UniqueConstraint(
            "record_id", "reviewer_id", "channel", "round", name="uq_safeguarding_alerts_once"
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("safeguarding_records.id", ondelete="CASCADE"), nullable=False
    )
    reviewer_id: Mapped[uuid.UUID] = _reviewer()
    channel: Mapped[str] = mapped_column(String(10), nullable=False)
    #: 0 when it was written; then the clock hour of each reminder after a day.
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    sent_at: Mapped[datetime] = _now()


class SafeguardingDevice(Base):
    """A phone or browser a reviewer turned notifications on for."""

    __tablename__ = "safeguarding_devices"

    id: Mapped[uuid.UUID] = _id()
    reviewer_id: Mapped[uuid.UUID] = _reviewer()
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = _now()


class SafeguardingSignIn(Base):
    """A code sent to a reviewer, then the session it opened. Digests only."""

    __tablename__ = "safeguarding_sign_ins"

    id: Mapped[uuid.UUID] = _id()
    reviewer_id: Mapped[uuid.UUID] = _reviewer()
    code_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    token_digest: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _now()
