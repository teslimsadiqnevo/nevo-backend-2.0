"""Stop adjusting one learner's lessons, after somebody objects (S196).

The data rights page (5.1) says Nevo will stop. While it is on, nothing Nevo
reads from the learner changes a lesson: it opens as it was written, with no
change of level, format or pace, no reshaped settings and nothing offered. The
learner's own choices still work, and so does marking.

A lesson under way carries STOPPED in its delivery state, so the reads that
only hold the sitting can tell. Lifting it takes effect from the next lesson.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.signal_event import LessonSession

STOPPED = "adjustmentsStopped"

#: What a lesson under way keeps: where the learner is and what they chose.
_KEPT = ("segmentChoices", "lessonPreferences", "runtime")


def stopped(student: Any) -> bool:
    return getattr(student, "adjustments_stopped_at", None) is not None


def stopped_here(sitting: Any) -> bool:
    return bool((getattr(sitting, "delivery_state", None) or {}).get(STOPPED))


def unadjusted() -> dict[str, Any]:
    """The same delivery every learner would get: the engine's own defaults."""

    from nevo.api.response_models import EngineConfig

    return {
        "engineConfig": EngineConfig().model_dump(by_alias=True, mode="json"),
        "accommodations": [],
        "accommodationEvidence": [],
        "capturedAt": datetime.now(UTC).isoformat(),
        STOPPED: True,
    }


async def set_stopped(
    session: AsyncSession, student: User, *, stop: bool, by_name: str | None
) -> None:
    if stop == stopped(student):
        return
    student.adjustments_stopped_at = datetime.now(UTC) if stop else None
    student.adjustments_stopped_by_name = by_name if stop else None
    if not stop:
        return
    for sitting in await session.scalars(
        select(LessonSession)
        .where(LessonSession.student_id == student.id, LessonSession.ended_at.is_(None))
        .with_for_update()
    ):
        held = sitting.delivery_state or {}
        sitting.delivery_state = {
            **{key: held[key] for key in _KEPT if key in held},
            **unadjusted(),
        }
