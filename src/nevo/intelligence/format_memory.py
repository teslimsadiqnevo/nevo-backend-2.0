"""Which format a learner's lessons open in, read from how they do in each.

Lydia, 21 Dec. Onboarding sets where a learner starts: Listen for one who used
the read-aloud, reading for everyone else. From there the adaptation owns it.
There is no lesson count, no window of lessons and no tally of taps. The
default moves when the learner's own results show another format carrying
them further, and moves back when that stops being true.

The read is per learner, across their lessons: each check they answered at
the first try, credited to the format its section was in when they answered
it, and each section they opened and quit, which counts as a miss there.
Quitting is the strongest sign a format is not working and answers cannot see
it, because a learner who quits never answers (Lydia, 23 Dec). Hints are left
out on purpose: asking for help is the support working, and counting it would
favour whichever format children ask for least help in.

A hand choice is one input, through the section it changed; a single switch
because the room was loud adds one or two answers to the evidence and cannot
move anything alone. A format needs min_answers pieces of evidence before it
is compared at all, so a couple of lucky answers never flip a default, and it
has to beat the starting format by the margin, so a near tie leaves it where
it is. The three numbers are a row in engine_settings, read at each lesson
start, so they move without a deploy (nevo.api.format_ops).

Pace and simpler wording are never read here: they are where a learner is,
which is meant to move (Lydia, 21 Dec). Nevo keeps what a learner chose and
how they did, never a label for them, and no teacher, parent or setting sees
it. The lesson's own delivery record says which way it opened and why.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

#: What a learner's lessons can open in. An activity is not one: no section
#: offers a choice of it, so a learner moved to it would open every section on
#: reading, Listen included (S180).
FORMATS = ("text", "audio", "visual")
#: How far back a learner's answers are read, at most.
READ_LIMIT = 1000
#: A section left for less than this is a pause: the bell went, or they come
#: back this afternoon. Coming back and finishing it clears it at any time.
QUIT_AFTER = timedelta(days=1)
#: Opened and closed again at once says nothing about the format.
OPENED_MS = 10_000

SETTINGS_KEY = "format_thresholds"


@dataclass(frozen=True, slots=True)
class Thresholds:
    """The bar against noise. Lydia agreed these as the start, 23 Dec."""

    #: Evidence a format needs before it is compared. Not a lesson count.
    min_answers: int = 8
    #: How much better another format must do, in percentage points.
    margin_points: int = 15
    #: The latest evidence per format that counts, so the read follows the
    #: learner as they change.
    recent_answers: int = 30


DEFAULTS = Thresholds()


async def current_thresholds(session: AsyncSession) -> Thresholds:
    from nevo.db.models.engine_setting import EngineSetting

    value = await session.scalar(
        select(EngineSetting.value)
        .where(EngineSetting.key == SETTINGS_KEY)
        .order_by(EngineSetting.id.desc())
        .limit(1)
    )
    if not value:
        return DEFAULTS
    return Thresholds(
        min_answers=value["minAnswers"],
        margin_points=value["marginPoints"],
        recent_answers=value["recentAnswers"],
    )


@dataclass(frozen=True, slots=True)
class FormatRead:
    default: str
    basis: str  # "onboarding" or "results"
    rates: dict[str, tuple[float, int]]
    thresholds: Thresholds = DEFAULTS

    def record(self) -> dict[str, Any]:
        """What Nevo did and why, for the lesson's own delivery record."""
        return {
            "basis": self.basis,
            "results": {
                key: {"rate": round(rate, 2), "evidence": count}
                for key, (rate, count) in self.rates.items()
            },
            "thresholds": {
                "minAnswers": self.thresholds.min_answers,
                "marginPoints": self.thresholds.margin_points,
                "recentAnswers": self.thresholds.recent_answers,
            },
        }


def starting_format(baseline: Mapping[str, Any] | None) -> str:
    read_aloud = (baseline or {}).get("read_aloud")
    used = isinstance(read_aloud, Mapping) and read_aloud.get("state") == "used"
    return "audio" if used else "text"


def section_format(
    delivery: Mapping[str, Any],
    segment_id: UUID | str | None,
    offered: Iterable[str] | None = None,
) -> str | None:
    """The format a section was in when its check was answered.

    ``offered`` is what the section can be taken in. One without the opening
    format opened on reading, so it counts for reading (S180). One worked
    through as an activity or a calculation was in none of the formats, and
    counts for none.
    """
    chosen = ((delivery.get("segmentChoices") or {}).get(str(segment_id)) or {}).get("modality")
    if chosen in FORMATS:
        return str(chosen)
    modes = None if offered is None else set(offered)
    if chosen or (modes and modes.isdisjoint(FORMATS)):
        return None
    opening = delivery.get("openingFormat")
    if opening in FORMATS and (modes is None or opening in modes):
        return str(opening)
    return "text"


async def _offered(
    session: AsyncSession, segment_ids: Iterable[UUID | str]
) -> dict[str, list[str]]:
    """What each section can be taken in, by section id."""
    from nevo.api.lesson_contracts import student_modalities
    from nevo.db.models.content import LessonSegment

    wanted = {UUID(str(item)) for item in segment_ids}
    if not wanted:
        return {}
    rows = await session.execute(
        select(
            LessonSegment.id,
            LessonSegment.content_type,
            LessonSegment.available_modalities,
            LessonSegment.audio_variant,
            LessonSegment.visual_variant,
            LessonSegment.calculation_variant,
            LessonSegment.body.is_not(None).label("body"),
        ).where(LessonSegment.id.in_(wanted))
    )
    return {str(row.id): student_modalities(row) for row in rows}  # type: ignore[no-untyped-call]


def decide(
    start: str, evidence: Iterable[tuple[str, bool]], bar: Thresholds = DEFAULTS
) -> FormatRead:
    """The default, from evidence newest first as (format, carried them).

    Right at the first try carried them; wrong, or a section they quit, did not.
    """
    held: dict[str, list[bool]] = defaultdict(list)
    for fmt, carried in evidence:
        if len(held[fmt]) < bar.recent_answers:
            held[fmt].append(carried)
    rates = {fmt: (sum(values) / len(values), len(values)) for fmt, values in held.items()}
    ready = {fmt: rate for fmt, (rate, count) in rates.items() if count >= bar.min_answers}
    if start not in ready:
        return FormatRead(start, "onboarding", rates, bar)
    best = max(ready, key=lambda fmt: ready[fmt])
    # Rounded: 0.8 - 0.65 is a hair under 0.15 in floating point.
    if best != start and round((ready[best] - ready[start]) * 100, 6) >= bar.margin_points:
        return FormatRead(best, "results", rates, bar)
    return FormatRead(start, "results" if len(ready) > 1 else "onboarding", rates, bar)


@dataclass(frozen=True, slots=True)
class Visit:
    """One time a learner was on a section, as the player logged leaving it."""

    lesson_id: UUID
    segment_id: str
    order: int
    left_at: datetime
    duration_ms: int
    #: Null for a section taken in none of the formats.
    fmt: str | None
    #: The sitting was left, not finished and not still open.
    exited: bool


def quit_sections(
    visits: Iterable[Visit],
    *,
    last_order: Mapping[UUID, int],
    finished_lessons: set[UUID],
    passed: set[str],
    now: datetime,
) -> list[tuple[datetime, str]]:
    """Sections opened, left with the lesson, and never got past, as (when, format).

    A learner leaves a lesson from the furthest section they reached, so that
    is the only one that can have been quit. It was not if the lesson was
    finished in any sitting, its check was got right, they came back, or it is
    the last section, where leaving cannot be told from being done.
    """
    furthest: dict[UUID, Visit] = {}
    for visit in visits:
        held = furthest.get(visit.lesson_id)
        if held is None or (visit.order, visit.left_at) > (held.order, held.left_at):
            furthest[visit.lesson_id] = visit
    return [
        (visit.left_at, visit.fmt)
        for lesson_id, visit in furthest.items()
        if visit.exited
        and visit.fmt is not None
        and lesson_id not in finished_lessons
        and visit.segment_id not in passed
        and visit.order < last_order.get(lesson_id, 0)
        and visit.duration_ms >= OPENED_MS
        and now - visit.left_at >= QUIT_AFTER
    ]


async def _quits(
    session: AsyncSession, student_id: UUID, passed: set[str]
) -> list[tuple[datetime, str]]:
    from nevo.db.models.content import LessonSegment
    from nevo.db.models.signal_event import LessonSession, SignalEvent
    from nevo.domain.signal_events.vocabulary import LessonCompletionStatus, SignalEventType

    rows = (
        await session.execute(
            select(
                LessonSession.lesson_id,
                LessonSession.completion_status,
                LessonSession.delivery_state,
                SignalEvent.event_data,
                SignalEvent.timestamp,
            )
            .join(LessonSession, LessonSession.id == SignalEvent.session_id)
            .where(
                SignalEvent.student_id == student_id,
                LessonSession.student_id == student_id,
                SignalEvent.event_type == SignalEventType.TIME_ON_SEGMENT,
                LessonSession.lesson_id.is_not(None),
            )
            .order_by(SignalEvent.timestamp.desc())
            .limit(READ_LIMIT)
        )
    ).all()
    if not rows:
        return []
    lesson_ids = {row.lesson_id for row in rows}
    finished = set(
        await session.scalars(
            select(LessonSession.lesson_id).where(
                LessonSession.student_id == student_id,
                LessonSession.lesson_id.in_(lesson_ids),
                LessonSession.completion_status == LessonCompletionStatus.COMPLETED,
            )
        )
    )
    orders: dict[str, int] = {}
    last_order: dict[UUID, int] = {}
    for segment_id, lesson_id, order in await session.execute(
        select(LessonSegment.id, LessonSegment.lesson_id, LessonSegment.sequence_order).where(
            LessonSegment.lesson_id.in_(lesson_ids)
        )
    ):
        orders[str(segment_id)] = order
        last_order[lesson_id] = max(order, last_order.get(lesson_id, 0))
    seen = {str(row.event_data.get("segmentId")) for row in rows}
    offered = await _offered(session, seen & orders.keys())
    visits = []
    for row in rows:
        section = str(row.event_data.get("segmentId"))
        duration = row.event_data.get("durationMs")
        if section not in orders or not isinstance(duration, int | float):
            continue
        visits.append(
            Visit(
                lesson_id=row.lesson_id,
                segment_id=section,
                order=orders[section],
                left_at=row.timestamp,
                duration_ms=int(duration),
                fmt=section_format(row.delivery_state or {}, section, offered.get(section)),
                exited=row.completion_status == LessonCompletionStatus.EXITED,
            )
        )
    return quit_sections(
        visits,
        last_order=last_order,
        finished_lessons={lesson_id for lesson_id in finished if lesson_id is not None},
        passed=passed,
        now=datetime.now(UTC),
    )


async def format_read(session: AsyncSession, student: Any) -> FormatRead:
    from nevo.db.models.product import LessonQuestionAttempt
    from nevo.db.models.signal_event import LessonSession

    rows = (
        await session.execute(
            select(
                LessonQuestionAttempt.segment_id,
                LessonQuestionAttempt.question_id,
                LessonQuestionAttempt.correct,
                LessonQuestionAttempt.attempt_number,
                LessonQuestionAttempt.submitted_at,
                LessonSession.delivery_state,
            )
            .join(LessonSession, LessonSession.id == LessonQuestionAttempt.session_id)
            .where(
                LessonQuestionAttempt.student_id == student.id,
                LessonQuestionAttempt.correct.is_not(None),
                LessonQuestionAttempt.segment_id.is_not(None),
            )
            .order_by(LessonQuestionAttempt.submitted_at.desc())
            .limit(READ_LIMIT)
        )
    ).all()
    first = [row for row in rows if row.attempt_number == 1]
    offered = await _offered(session, {row.segment_id for row in first})
    evidence: list[tuple[datetime, str, bool]] = []
    for row in first:
        delivery = row.delivery_state or {}
        answered = delivery.get("answeredFormats") or {}
        # As it was when they answered. Sittings before 31 Dec 2026 did not
        # keep it, so those are read from the section's last choice.
        fmt = (
            answered[row.question_id]
            if row.question_id in answered
            else section_format(delivery, row.segment_id, offered.get(str(row.segment_id)))
        )
        if fmt is not None:
            evidence.append((row.submitted_at, fmt, bool(row.correct)))
    passed = {str(row.segment_id) for row in rows if row.correct}
    evidence += [(when, fmt, False) for when, fmt in await _quits(session, student.id, passed)]
    evidence.sort(key=lambda item: item[0], reverse=True)
    return decide(
        starting_format(student.baseline_profile),
        [(fmt, carried) for _, fmt, carried in evidence],
        await current_thresholds(session),
    )


async def opening_source(session: AsyncSession, student: Any, sitting: Any) -> Any:
    """What a lesson read takes its opening format from.

    The sitting, which froze it when the lesson started. Before the first start
    there is none, so the same read is made here (S180): otherwise the app draws
    the lesson in one format and changes it once the session begins.
    """
    if sitting is not None:
        return sitting
    read = await format_read(session, student)
    opening = {"openingFormat": read.default} if read.default != "text" else {}
    return SimpleNamespace(delivery_state=opening)
