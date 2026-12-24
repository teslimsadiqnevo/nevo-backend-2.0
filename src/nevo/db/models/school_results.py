"""School-supplied marks, distinct from Nevo's checks and concept mastery."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class SchoolAssessment(Base):
    __tablename__ = "school_assessments"
    __table_args__ = (
        UniqueConstraint("school_id", "client_assessment_id", name="school_assessment_client"),
        CheckConstraint("max_mark > 0", name="positive_maximum"),
        CheckConstraint(
            "period_start <= assessed_on AND assessed_on <= period_end", name="assessment_in_period"
        ),
        Index("ix_school_assessments_school_date", "school_id", "assessed_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=func.gen_random_uuid()
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False
    )
    class_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("classes.id", ondelete="RESTRICT"), nullable=False
    )
    client_assessment_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    academic_period: Mapped[str] = mapped_column(String(80), nullable=False)
    subject: Mapped[str] = mapped_column(String(120), nullable=False)
    scale: Mapped[str] = mapped_column(String(40), nullable=False)
    max_mark: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    assessed_on: Mapped[date] = mapped_column(Date, nullable=False)
    provenance: Mapped[str] = mapped_column(String(500), nullable=False)
    concept_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SchoolAssessmentResult(Base):
    __tablename__ = "school_assessment_results"
    __table_args__ = (
        UniqueConstraint("assessment_id", "student_id", name="assessment_student"),
        CheckConstraint("status IN ('scored', 'absent', 'missing')", name="status_known"),
        CheckConstraint(
            "(status = 'scored' AND mark IS NOT NULL AND mark >= 0) OR "
            "(status <> 'scored' AND mark IS NULL)",
            name="mark_matches_status",
        ),
        CheckConstraint("revision > 0", name="positive_revision"),
        Index("ix_school_results_student", "student_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=func.gen_random_uuid()
    )
    assessment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("school_assessments.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    mark: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SchoolAssessmentResultRevision(Base):
    __tablename__ = "school_assessment_result_revisions"
    __table_args__ = (
        UniqueConstraint("result_id", "revision", name="school_result_revision"),
        CheckConstraint("length(btrim(reason)) > 0", name="reason_required"),
        Index("ix_school_result_revisions_student_date", "student_id", "recorded_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=func.gen_random_uuid()
    )
    result_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("school_assessment_results.id", ondelete="CASCADE"), nullable=False
    )
    assessment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("school_assessments.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    current: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
