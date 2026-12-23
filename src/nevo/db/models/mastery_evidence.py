"""Internal, immutable evidence of the engine's update for one marked attempt."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class MasteryTransitionEvidence(Base):
    __tablename__ = "mastery_transition_evidence"
    __table_args__ = (
        CheckConstraint("route IN ('individual', 'school')", name="route_known"),
        CheckConstraint(
            "level_status IN ('collected', 'collection_disabled', 'unsupported_source', "
            "'unlevelled', 'unreviewed', 'missing_timing', 'unapproved')",
            name="level_status_known",
        ),
        CheckConstraint(
            "mastery_level IS NULL OR mastery_level IN ('knowledge', 'application', 'analysis')",
            name="level_known",
        ),
        CheckConstraint(
            "level_status <> 'collected' OR "
            "(mastery_level IS NOT NULL AND level_after IS NOT NULL)",
            name="collected_has_level",
        ),
        Index(
            "ix_mastery_evidence_student_concept_time", "student_id", "concept_id", "occurred_at"
        ),
        Index("ix_mastery_evidence_route_time", "route", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Historical references deliberately have no content/session/attempt FKs:
    # removing a lesson must not remove or rewrite observed learning history.
    # The learner FK and the normal retention purge still erase this evidence.
    attempt_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    lesson_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    segment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    question_id: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    route: Mapped[str] = mapped_column(String(16), nullable=False)
    school_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    class_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    evidence_version: Mapped[int] = mapped_column(Integer, nullable=False)
    question_version: Mapped[str] = mapped_column(String(64), nullable=False)
    marking_key_version: Mapped[str | None] = mapped_column(String(64))
    attempt_context: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    started_from_seed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    mastery_before: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    mastery_after: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    mastery_level: Mapped[str | None] = mapped_column(String(20))
    level_status: Mapped[str] = mapped_column(String(24), nullable=False)
    level_before: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    level_after: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    collection_context: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
