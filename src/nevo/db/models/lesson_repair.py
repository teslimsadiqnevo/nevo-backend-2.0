"""What the lesson repair worker found, what it did, and how to put it back."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base

KINDS = (
    "calculation_steps",
    "raw_text",
    # Parts a section was left without (content_parsing/missing_parts).
    "reading_versions",
    "check_help",
    "practice",
)
STATUSES = (
    "waiting",
    "working",
    "repaired",
    "proposed",
    "failed",
    "undone",
    "dismissed",
)


class LessonRepair(Base):
    """One fault in one section. A section is tried once per kind, ever."""

    __tablename__ = "lesson_repairs"
    __table_args__ = (
        UniqueConstraint("segment_id", "kind", name="uq_lesson_repairs_segment_kind"),
        CheckConstraint(f"kind IN {KINDS}", name="kind_known"),
        CheckConstraint(f"status IN {STATUSES}", name="status_known"),
        Index("ix_lesson_repairs_lesson_id", "lesson_id"),
        Index("ix_lesson_repairs_status_found_at", "status", "found_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    #: The content goes with the lesson, and so does this copy of it.
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lesson_segments.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    #: What went wrong when the lesson was made, as the parser recorded it.
    cause: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="waiting", server_default="waiting"
    )
    #: Why it is waiting or failed; null otherwise.
    note: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tries: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    #: The section as it was, and the section or sections that replace it.
    before: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    after: Mapped[list[dict[str, object]] | None] = mapped_column(JSONB(none_as_null=True))
    added_segment_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    found_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The teacher who approved, dismissed or undid it; null for Nevo itself.
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When support was told this cause keeps coming back.
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
