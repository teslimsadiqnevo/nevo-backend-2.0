"""Class moves that happen later (S135) and the whole-school year-end run (S145)."""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class ScheduledClassMove(Base):
    """A move into another class on a later day (S135, AO-070).

    Applied by the hourly job on its day as an ordinary move, with the same
    history row. Until then the student record shows it as scheduled.
    """

    __tablename__ = "scheduled_class_moves"
    __table_args__ = (
        Index("ix_scheduled_class_moves_due", "status", "effective_on"),
        Index("ix_scheduled_class_moves_student", "student_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    to_class_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("classes.id", ondelete="CASCADE"), nullable=False
    )
    effective_on: Mapped[date] = mapped_column(Date, nullable=False)
    #: scheduled, applied or cancelled.
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="scheduled")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class YearEndRun(Base):
    """One committed whole-school year-end move (S145, D12b).

    ``moves`` keeps each pupil's from and to (to null for finishing school),
    so Undo puts every pupil back where the run found them, within 7 days.
    """

    __tablename__ = "year_end_runs"
    __table_args__ = (Index("ix_year_end_runs_school", "school_id", "committed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="CASCADE"), nullable=False
    )
    committed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    committed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    undo_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: S175: what the undo put back, and what it left alone.
    undone_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    skipped_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: S173: the academic year this run closed; one standing run a year.
    academic_session: Mapped[str | None] = mapped_column(String(20), nullable=True)
    moves: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
