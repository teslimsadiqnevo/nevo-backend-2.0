import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class DecisionTrace(Base):
    """What the engine decided and what it decided on. Internal only.

    The /me scenario harness (28 Nov 2026, section 2): the level it pitched,
    the mechanism for each block, the prerequisite it went to, the signals it
    used and the ones it had none for. A test asserts the decision from here
    instead of the pixels. No route serves this table; a test holds the API
    to that (tests/test_decision_trace_is_internal.py).
    """

    __tablename__ = "decision_traces"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('lesson_start', 'lesson_prepared', 'adaptation', 'check')", name="kind_known"
        ),
        Index("ix_decision_traces_learner_created", "learner_id", "created_at"),
        Index("ix_decision_traces_lesson_created", "lesson_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    #: Who it was decided for. For a lesson's preparation, who uploaded it.
    learner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    lesson_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=True
    )
    decided: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    signals_used: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    signals_missing: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
