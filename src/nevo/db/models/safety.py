import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class ContentSafetyEvent(Base):
    __tablename__ = "content_safety_events"
    #: Refusals by lesson and by upload, for cost and refusal rate per lesson
    #: and per subject (Lydia, 2 Dec). The ids live in lesson_context.
    __table_args__ = (
        Index(
            "ix_content_safety_events_lesson",
            text("(lesson_context->>'lesson_id')"),
            postgresql_where=text("lesson_context->>'lesson_id' IS NOT NULL"),
        ),
        Index(
            "ix_content_safety_events_upload",
            text("(lesson_context->>'upload_id')"),
            postgresql_where=text("lesson_context->>'upload_id' IS NOT NULL"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    school_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE")
    )
    phase: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(20))
    categories: Mapped[list[Any]] = mapped_column(JSONB)
    findings: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    #: One sentence from the checker that made this decision, for the weekly
    #: adjudication to read. Nullable: it is a sentence we asked for and may
    #: not get, and a missing one must never fail the check that produced it.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: What a learner typed: distress, self_harm, or harm where a person may
    #: be the cause. Null for everything else. Harm is never told to a parent.
    concern: Mapped[str | None] = mapped_column(String(20), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lesson_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    review_material: Mapped[str | None] = mapped_column(Text, nullable=True)
    material_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_label: Mapped[str | None] = mapped_column(String(32))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The text behind a finding we allowed through.
    #:
    #: Lydia's condition on Option A: a privacy_abuse finding on Nevo's own
    #: lesson text no longer blocks, and is still recorded with the text so a
    #: true positive would show. Null for everything else - storing the
    #: material for every decision would keep every lesson several times
    #: over, and the ones worth reading are the ones we did not act on.
    allowed_material: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SafeguardingNotice(Base):
    """That Nevo told somebody a child may be at risk.

    Lydia, 28 December: Nevo tells the school's Learning Support promptly and
    records that it did; with none, the founding admin; on /me, the adult
    learner themselves. One row for each person told, or one saying nobody
    could be, which goes on the record rather than passing in silence. The
    notification itself is a message its reader can lose; this is not.
    """

    __tablename__ = "safeguarding_notices"
    __table_args__ = (
        Index(
            "uq_safeguarding_notices_event_recipient",
            "event_id",
            "recipient_user_id",
            unique=True,
            postgresql_where=text("recipient_user_id IS NOT NULL"),
        ),
        Index(
            "uq_safeguarding_notices_event_nobody",
            "event_id",
            unique=True,
            postgresql_where=text("outcome = 'nobody_to_tell'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("content_safety_events.id", ondelete="CASCADE"), nullable=False
    )
    #: told (Learning Support), told_founding_admin, told_on_screen or
    #: told_guardian (/me), for_review (/me, a child who may be being harmed
    #: or may hurt themselves: see SafeguardingRecord), or
    #: nobody_to_tell when the school had neither.
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    #: As it was then: the account may later be renamed or closed.
    recipient_name: Mapped[str | None] = mapped_column(String(250), nullable=True)
    #: Its email, whose delivery is read from the email's own record.
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SafetyEventOpening(Base):
    """That somebody at the school was handed a safeguarding entry (S213).

    Lydia, 29 December: every opening is logged, with who and when, as the
    data sharing agreement (3.8) promises. The name is copied, so that it
    outlives the reader's account; the row goes when the entry itself does.
    """

    __tablename__ = "safety_event_openings"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("content_safety_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    opened_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    opened_by_name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: list, seen (pressing Seen hands the entry over again) or profile.
    place: Mapped[str] = mapped_column(String(16), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SafetyReviewAccess(Base):
    __tablename__ = "safety_review_access"
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("content_safety_events.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
