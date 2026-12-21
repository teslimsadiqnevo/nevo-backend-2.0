"""Which format a learner's lessons open in, read from how they do in each.

Lydia, 21 Dec. Onboarding sets where a learner starts: Listen for one who used
the read-aloud, reading for everyone else. From there the adaptation owns it.
There is no lesson count, no window of lessons and no tally of taps. The
default moves when the learner's own results show another format carrying
them further, and moves back when that stops being true.

The read is per learner, across their lessons: each check they answered at
the first try, credited to the format its section was in when they answered
it. A hand choice is one input, through the section it changed; a single
switch because the room was loud adds one or two answers to the evidence and
cannot move anything alone. A format needs MIN_ANSWERS answers before it is
compared at all, so a couple of lucky answers never flip a default, and it
has to beat the starting format by MARGIN, so a near tie leaves it where it is.

Pace and simpler wording are never read here: they are where a learner is,
which is meant to move (Lydia, 21 Dec). Nevo keeps what a learner chose and
how they did, never a label for them, and no teacher, parent or setting sees
it. The lesson's own delivery record says which way it opened and why.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

FORMATS = ("text", "audio", "visual", "interactive")
#: Answers a format needs before it is compared. A bar against noise, not a
#: lesson count.
MIN_ANSWERS = 8
#: The most recent answers per format that count, so the read follows the
#: learner as they change rather than averaging in how they were months ago.
RECENT_ANSWERS = 30
#: How much better another format must do before the default moves.
MARGIN = 0.15
#: How far back a learner's answers are read, at most.
READ_LIMIT = 1000


@dataclass(frozen=True, slots=True)
class FormatRead:
    default: str
    basis: str  # "onboarding" or "results"
    rates: dict[str, tuple[float, int]]

    def record(self) -> dict[str, Any]:
        """What Nevo did and why, for the lesson's own delivery record."""
        return {
            "basis": self.basis,
            "results": {
                key: {"firstTryRate": round(rate, 2), "answers": count}
                for key, (rate, count) in self.rates.items()
            },
        }


def starting_format(baseline: Mapping[str, Any] | None) -> str:
    read_aloud = (baseline or {}).get("read_aloud")
    used = isinstance(read_aloud, Mapping) and read_aloud.get("state") == "used"
    return "audio" if used else "text"


def section_format(delivery: Mapping[str, Any], segment_id: UUID | str | None) -> str:
    """The format a section was in when its check was answered."""
    chosen = ((delivery.get("segmentChoices") or {}).get(str(segment_id)) or {}).get("modality")
    if chosen in FORMATS:
        return str(chosen)
    opening = delivery.get("openingFormat")
    return str(opening) if opening in FORMATS else "text"


def decide(start: str, answers: Iterable[tuple[str, bool]]) -> FormatRead:
    """The default, from answers newest first as (format, right at the first try)."""
    held: dict[str, list[bool]] = defaultdict(list)
    for fmt, right in answers:
        if len(held[fmt]) < RECENT_ANSWERS:
            held[fmt].append(right)
    rates = {fmt: (sum(values) / len(values), len(values)) for fmt, values in held.items()}
    ready = {fmt: rate for fmt, (rate, count) in rates.items() if count >= MIN_ANSWERS}
    if start not in ready:
        return FormatRead(start, "onboarding", rates)
    best = max(ready, key=lambda fmt: ready[fmt])
    if best != start and ready[best] - ready[start] >= MARGIN:
        return FormatRead(best, "results", rates)
    return FormatRead(start, "results" if len(ready) > 1 else "onboarding", rates)


async def format_read(session: AsyncSession, student: Any) -> FormatRead:
    from nevo.db.models.product import LessonQuestionAttempt
    from nevo.db.models.signal_event import LessonSession

    rows = await session.execute(
        select(
            LessonQuestionAttempt.segment_id,
            LessonQuestionAttempt.correct,
            LessonSession.delivery_state,
        )
        .join(LessonSession, LessonSession.id == LessonQuestionAttempt.session_id)
        .where(
            LessonQuestionAttempt.student_id == student.id,
            LessonQuestionAttempt.attempt_number == 1,
            LessonQuestionAttempt.correct.is_not(None),
            LessonQuestionAttempt.segment_id.is_not(None),
        )
        .order_by(LessonQuestionAttempt.submitted_at.desc())
        .limit(READ_LIMIT)
    )
    answers = [
        (section_format(delivery or {}, segment_id), bool(correct))
        for segment_id, correct, delivery in rows
    ]
    return decide(starting_format(student.baseline_profile), answers)
