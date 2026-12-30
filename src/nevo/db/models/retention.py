import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class LearnerPurgeReceipt(Base):
    __tablename__ = "learner_purge_receipts"
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), unique=True
    )
    school_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="SET NULL"), index=True
    )
    subject_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending")
    object_paths: Mapped[list[Any]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    counts: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(60))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KeptConsent(Base):
    """Proof of a consent, kept twelve months after the child's account closes (S195).

    A copy, because the consent record goes with the rest of the child's
    records and names nobody once the accounts it points at are cleared. It
    points at no account itself: child_id only finds the signed form's file.
    """

    __tablename__ = "kept_consents"
    __table_args__ = (
        UniqueConstraint("child_id", "consent_type", name="uq_kept_consents_child_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    child_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    school_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="SET NULL")
    )
    child_name: Mapped[str | None] = mapped_column(String(255))
    consent_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40))
    given_by_name: Mapped[str | None] = mapped_column(String(255))
    relationship: Mapped[str | None] = mapped_column(String(80))
    given_via: Mapped[str | None] = mapped_column(String(40))
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    signed_on: Mapped[date | None] = mapped_column(Date)
    notice_version: Mapped[str | None] = mapped_column(String(40))
    last_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence_storage_path: Mapped[str | None] = mapped_column(Text)
    account_closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
