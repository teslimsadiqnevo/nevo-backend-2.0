"""The format a learner usually takes lessons in, remembered from their choices.

Lydia, 21 Dec. Format is how a learner takes material in, a preference and
reasonably stable, so the next lesson opens that way. Pace and simpler wording
are where a learner currently is, a position that is supposed to move, so they
are never remembered: remembering them would freeze somebody's depth.

A finished lesson's format is the one most of its sections were in, not the
one tapped: one tap at the start that sticks is the same as choosing it. Three
of the last five finished lessons in one format is a pattern, over a rolling
window, so it follows the learner when their choices change. Until a pattern
exists, onboarding's read-aloud decides the first lesson and nothing after.

Nevo stores what a learner chose, never what they are. This is read only to
open a lesson; it has no label, and no teacher, parent or setting sees it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

WINDOW = 5
PATTERN = 3
FORMATS = ("text", "audio", "visual", "interactive")


def lesson_format(delivery: Mapping[str, Any], segment_ids: Iterable[UUID | str]) -> str | None:
    """The format most of one finished lesson's sections were in.

    A section with no choice of its own was in the format the lesson opened
    in, else reading. A tie is no single format.
    """
    choices = delivery.get("segmentChoices") or {}
    opening = delivery.get("openingFormat") or "text"
    counts: Counter[str] = Counter()
    for segment_id in segment_ids:
        chosen = (choices.get(str(segment_id)) or {}).get("modality")
        counts[chosen if chosen in FORMATS else opening] += 1
    ranked = counts.most_common(2)
    if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0]


def pattern(formats: Iterable[str | None]) -> str | None:
    """A format held in PATTERN of the last WINDOW finished lessons, newest first."""
    counts = Counter(value for value in list(formats)[:WINDOW] if value)
    held = [value for value, count in counts.items() if count >= PATTERN]
    return held[0] if held else None


async def usual_format(session: AsyncSession, student_id: UUID) -> str | None:
    from nevo.db.models.content import LessonSegment
    from nevo.db.models.signal_event import LessonSession
    from nevo.domain.signal_events.vocabulary import LessonCompletionStatus

    finished = (
        await session.execute(
            select(LessonSession.lesson_id, LessonSession.delivery_state)
            .where(
                LessonSession.student_id == student_id,
                LessonSession.completion_status == LessonCompletionStatus.COMPLETED,
                LessonSession.lesson_id.is_not(None),
            )
            .order_by(LessonSession.started_at.desc())
            .limit(WINDOW)
        )
    ).all()
    if len(finished) < PATTERN:
        return None
    lesson_ids = {row.lesson_id for row in finished}
    segments: dict[UUID, list[UUID]] = {}
    for lesson_id, segment_id in await session.execute(
        select(LessonSegment.lesson_id, LessonSegment.id).where(
            LessonSegment.lesson_id.in_(lesson_ids)
        )
    ):
        segments.setdefault(lesson_id, []).append(segment_id)
    return pattern(
        lesson_format(row.delivery_state or {}, segments.get(row.lesson_id, [])) for row in finished
    )
