"""What the engine believes about a learner: onboarding, moved by their lessons.

Onboarding is ten minutes on one day. The profile written after each finished
lesson sees how they actually work, and until 20 December 2026 it was read only
where onboarding had left a gap, so a lesson never changed the next one.

Now a learner starts from onboarding (or from the middle, with none) and their
lessons pull that towards what they show. One lesson moves it a third of the
way, two a half, and five, the most counted, about seven tenths, so one odd
lesson cannot swing it and a run of them can. A low-confidence rating moves
nothing.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.learner_profile import LearnerProfile, LearnerProfileHistory
from nevo.domain.intelligence.entities import LearnerProfileSnapshot
from nevo.domain.learner_profiles.vocabulary import ConfidenceLevel

#: A rating of three of five: neither support nor stretch.
MIDDLE_MEMORY = 3.0
#: The window a break offer may fall in, and the one used when nothing is known.
SHORTEST_WINDOW = 5.0
LONGEST_WINDOW = 20.0
MOST_LESSONS = 5
#: How many lessons onboarding is worth.
ONBOARDING_WEIGHT = 2


def window_minutes(rating: int) -> float:
    """An attention rating, 1 to 5, as minutes before a break is offered.

    The rating was read as minutes until 20 December 2026: a learner rated 3
    was due a break after five.
    """

    share = (min(5, max(1, rating)) - 1) / 4
    return SHORTEST_WINDOW + share * (LONGEST_WINDOW - SHORTEST_WINDOW)


def moved_by_lessons(start: float, observed: float, lessons: int) -> float:
    counted = min(max(0, lessons), MOST_LESSONS)
    return start + (observed - start) * counted / (counted + ONBOARDING_WEIGHT)


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


async def learner_state(session: AsyncSession, student: User | None) -> LearnerProfileSnapshot:
    """Working memory, 1 to 5, and the attention window in minutes. None is not known."""

    if student is None:
        return LearnerProfileSnapshot()
    baseline = student.baseline_profile or {}
    memory = _number(baseline.get("working_memory_capacity"))
    window = _number(baseline.get("attention_span_minutes"))
    profile = await session.scalar(
        select(LearnerProfile).where(LearnerProfile.learner_id == student.id)
    )
    from_lessons = False
    if profile is not None:
        low, history = ConfidenceLevel.LOW, LearnerProfileHistory
        memory_lessons, attention_lessons = (
            await session.execute(
                select(
                    func.count().filter(
                        history.working_memory_capacity.is_not(None),
                        history.working_memory_capacity_confidence != low,
                    ),
                    func.count().filter(
                        history.attention_span.is_not(None),
                        history.attention_span_confidence != low,
                    ),
                ).where(history.learner_id == student.id)
            )
        ).one()
        rating = profile.working_memory_capacity
        if rating is not None and profile.working_memory_capacity_confidence is not low:
            memory = moved_by_lessons(
                MIDDLE_MEMORY if memory is None else memory, rating, memory_lessons
            )
            from_lessons = memory_lessons > 0
        rating = profile.attention_span
        if rating is not None and profile.attention_span_confidence is not low:
            window = moved_by_lessons(
                LONGEST_WINDOW if window is None else window,
                window_minutes(rating),
                attention_lessons,
            )
            from_lessons = from_lessons or attention_lessons > 0
    return LearnerProfileSnapshot(
        working_memory_capacity=round(memory) if memory is not None else None,
        attention_span=round(window) if window is not None else None,
        from_lessons=from_lessons,
    )
