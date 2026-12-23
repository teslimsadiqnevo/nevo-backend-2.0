"""Practice items and what learners answered (Lydia's breakdown, 23 Dec)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class PracticeItem(Base):
    __tablename__ = "practice_items"
    __table_args__ = (
        CheckConstraint("kind IN ('execution', 'scenario')", name="kind_known"),
        CheckConstraint(
            "status IN ('pending_review', 'approved', 'withdrawn')", name="status_known"
        ),
        Index("ix_practice_items_lesson", "lesson_id"),
        Index(
            "uq_practice_items_live_segment_kind",
            "segment_id",
            "kind",
            unique=True,
            postgresql_where=text("status <> 'withdrawn'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lesson_segments.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    #: type, prompt, parts, groups, sentence, unit, answer and explanation:
    #: nevo.content_parsing.practice.clean_item. The answer never leaves the
    #: server except as the reveal after a second miss, or to a teacher.
    item: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    #: The section text it was written from; an edited section is not served it.
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PracticeAttempt(Base):
    __tablename__ = "practice_attempts"
    __table_args__ = (
        UniqueConstraint(
            "student_id", "client_attempt_id", name="uq_practice_attempts_client_attempt"
        ),
        Index("ix_practice_attempts_student_item", "student_id", "item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("practice_items.id", ondelete="CASCADE"), nullable=False
    )
    client_attempt_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    answer: Mapped[object] = mapped_column(JSONB, nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
