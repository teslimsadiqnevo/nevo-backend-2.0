"""A dated record of what Nevo did for a child: accommodations and adaptations.

Moved out of `nevo.api.learning_support_records` verbatim (logic unchanged).
Not a score over time: every figure here is a count of the software's own
actions or a value it already stores.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.learner_profile import LearnerProfileHistory
from nevo.db.models.learning_support import AccommodationChange
from nevo.db.models.signal_event import SignalEvent
from nevo.domain.intelligence.vocabulary import AccommodationType
from nevo.domain.learning_support.vocabulary import AccommodationChangeAction
from nevo.domain.signal_events.vocabulary import SignalEventType

#: The events that are Nevo adapting a lesson to a learner. Counted weekly and
#: unsmoothed: a rolling average hides the week something changed, which is
#: the only week anybody is looking for.
ADAPTATION_EVENTS = (
    SignalEventType.SIMPLIFY_TRIGGER,
    SignalEventType.EXPAND_TRIGGER,
    SignalEventType.SLOWER_TRIGGER,
    SignalEventType.MODALITY_SUGGESTION_SHOWN,
    SignalEventType.MODALITY_SUGGESTION_ACCEPTED,
    SignalEventType.MODALITY_MANUAL_SWITCH,
    SignalEventType.BREAK_SUGGESTED,
)

MAX_WEEKS = 52

# Functional support history; do not disguise a modality preference as mastery.
SERIES_DIMENSIONS = (
    ("cognitiveLoadThreshold", "cognitive_load_threshold"),
    ("processingSpeed", "processing_speed"),
)


@dataclass
class WeeklyCountRow:
    week_starting: object
    count: int


@dataclass
class DimensionPointRow:
    recorded_at: datetime
    value: str | None
    confidence: str


@dataclass
class DimensionSeriesRow:
    dimension: str
    points: list[DimensionPointRow]


@dataclass
class AccommodationHistoryResult:
    changes: list[AccommodationChange]
    adaptations_per_week: list[WeeklyCountRow]
    series: list[DimensionSeriesRow]


async def active_accommodations_by_student(
    session: AsyncSession, school_id: UUID
) -> list[tuple[User, list[AccommodationType], datetime | None]]:
    """Current inferred delivery adjustments across a school, per student."""
    students = list(
        await session.scalars(
            select(User)
            .where(User.school_id == school_id, User.role == "student")
            .order_by(User.first_name, User.last_name)
        )
    )
    if not students:
        return []
    changes = list(
        await session.scalars(
            select(AccommodationChange)
            .where(AccommodationChange.student_id.in_([student.id for student in students]))
            .order_by(AccommodationChange.occurred_at.desc())
        )
    )
    latest: dict[tuple[UUID, AccommodationType], AccommodationChange] = {}
    for change in changes:
        latest.setdefault((change.student_id, change.accommodation), change)
    return [
        (
            student,
            sorted(
                {
                    accommodation
                    for (student_id, accommodation), change in latest.items()
                    if student_id == student.id and change.action is AccommodationChangeAction.ADDED
                },
                key=lambda item: item.value,
            ),
            max(
                (
                    change.occurred_at
                    for (student_id, _), change in latest.items()
                    if student_id == student.id
                ),
                default=None,
            ),
        )
        for student in students
    ]


def every_week(since: datetime, now: datetime, counts: dict[str, Any]) -> list[WeeklyCountRow]:
    """Every week in the window, oldest first, with 0 where nothing happened.

    S15, 25 November: weeks with no adaptations were left out, so the chart
    could not tell a quiet week from a missing one. Weeks start on Monday in
    UTC, the same as date_trunc('week') in the query that counts them.
    """

    first = since.date() - timedelta(days=since.weekday())
    last = now.date() - timedelta(days=now.weekday())
    weeks = []
    week = first
    while week <= last:
        weeks.append(WeeklyCountRow(week_starting=week, count=counts.get(week, 0)))
        week += timedelta(days=7)
    return weeks


def _series(history: list[LearnerProfileHistory]) -> list[DimensionSeriesRow]:
    series = []
    for label, column in SERIES_DIMENSIONS:
        points = []
        for row in history:
            value = getattr(row, column, None)
            confidence = getattr(row, f"{column}_confidence", None)
            points.append(
                DimensionPointRow(
                    recorded_at=row.created_at,
                    value=str(value) if value is not None else None,
                    confidence=confidence.value if confidence is not None else "unknown",
                )
            )
        series.append(DimensionSeriesRow(dimension=label, points=points))
    return series


async def accommodation_history(
    session: AsyncSession, student_id: UUID, weeks: int
) -> AccommodationHistoryResult:
    since = datetime.now(UTC) - timedelta(weeks=weeks)
    changes = await session.scalars(
        select(AccommodationChange)
        .where(
            AccommodationChange.student_id == student_id,
            AccommodationChange.occurred_at >= since,
        )
        .order_by(AccommodationChange.occurred_at.desc())
    )
    weekly = await session.execute(
        select(
            func.date_trunc("week", SignalEvent.timestamp).label("week"),
            func.count(SignalEvent.id),
        )
        .where(
            SignalEvent.student_id == student_id,
            SignalEvent.timestamp >= since,
            SignalEvent.event_type.in_(list(ADAPTATION_EVENTS)),
        )
        .group_by("week")
        .order_by("week")
    )
    history = await session.scalars(
        select(LearnerProfileHistory)
        .where(
            LearnerProfileHistory.learner_id == student_id,
            LearnerProfileHistory.created_at >= since,
        )
        .order_by(LearnerProfileHistory.created_at)
    )
    return AccommodationHistoryResult(
        changes=list(changes),
        adaptations_per_week=every_week(
            since,
            datetime.now(UTC),
            {week.date(): int(count) for week, count in weekly.all()},
        ),
        series=_series(list(history)),
    )


async def record_accommodation_changes(
    session: AsyncSession,
    *,
    student_id: UUID,
    active: set[AccommodationType],
    prompted_by: dict[AccommodationType, str],
    observed_over_lessons: int | None = None,
) -> list[AccommodationChange]:
    """Write down what changed since the last time we looked.

    Called where accommodations are worked out, so the log is a record of
    Nevo's decisions rather than of somebody happening to open a screen. A
    set that has not changed writes nothing.
    """

    previous = await _current_accommodations(session, student_id)
    now = datetime.now(UTC)
    written = []
    for accommodation in sorted(active - previous, key=lambda item: item.value):
        written.append(
            AccommodationChange(
                student_id=student_id,
                accommodation=accommodation,
                action=AccommodationChangeAction.ADDED,
                prompted_by=prompted_by.get(accommodation, "observed_pattern"),
                observed_over_lessons=observed_over_lessons,
                occurred_at=now,
            )
        )
    for accommodation in sorted(previous - active, key=lambda item: item.value):
        written.append(
            AccommodationChange(
                student_id=student_id,
                accommodation=accommodation,
                action=AccommodationChangeAction.REMOVED,
                prompted_by=prompted_by.get(accommodation, "pattern_no_longer_seen"),
                observed_over_lessons=observed_over_lessons,
                occurred_at=now,
            )
        )
    for row in written:
        session.add(row)
    return written


async def _current_accommodations(
    session: AsyncSession,
    student_id: UUID,
) -> set[AccommodationType]:
    """What is in force now, read back from the log itself.

    The log is the record, so it is also the source: holding the current set
    somewhere else would give two answers that can disagree.
    """

    rows = await session.execute(
        select(
            AccommodationChange.accommodation,
            AccommodationChange.action,
            func.row_number()
            .over(
                partition_by=AccommodationChange.accommodation,
                order_by=AccommodationChange.occurred_at.desc(),
            )
            .label("recency"),
        ).where(AccommodationChange.student_id == student_id)
    )
    return {
        accommodation
        for accommodation, action, recency in rows.all()
        if recency == 1 and action is AccommodationChangeAction.ADDED
    }
