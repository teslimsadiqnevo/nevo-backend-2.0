"""Marked paper-work evidence: each step's mark with the typed line (S138); never a photo."""

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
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


class PaperWorkEvidence(Base):
    __tablename__ = "paper_work_evidence"
    __table_args__ = (
        Index("ix_paper_work_evidence_student_created", "student_id", "created_at"),
        UniqueConstraint("client_submission_id", name="uq_paper_work_client_submission"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lesson_sessions.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lesson_segments.id", ondelete="CASCADE"), nullable=False
    )
    question_id: Mapped[str] = mapped_column(String(160), nullable=False)
    client_submission_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    marks: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    #: typed_no_camera, photo (the lines Nevo read; the photo itself is never
    #: kept, ADR 0009) or no_photo (Continue without it: a fact for the
    #: teacher, never a verdict that the child skipped; Lydia, 21 Dec).
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="typed_no_camera", default="typed_no_camera"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: S113: the teacher's note back to the child ("Send my note"). One per
    #: piece of work; sending again replaces it.
    teacher_note: Mapped[str | None] = mapped_column(Text)
    teacher_note_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    teacher_note_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
