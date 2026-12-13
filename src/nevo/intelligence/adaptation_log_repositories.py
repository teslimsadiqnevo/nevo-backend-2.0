from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.content import Lesson
from nevo.db.models.signal_event import LessonSession, SignalEvent
from nevo.domain.intelligence.entities import AdaptationEventLogRecord
from nevo.domain.signal_events.vocabulary import SignalEventType
from nevo.intelligence.adaptation_log import (
    ADAPTATION_EVENT_TYPES,
    adaptation_before_after,
    adaptation_plain_language,
    trigger_plain_language,
)


class SqlAlchemyAdaptationEventLogRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def events(
        self,
        *,
        school_id: UUID,
        class_id: UUID | None,
        student_id: UUID | None,
        lesson_id: UUID | None,
        event_types: frozenset[SignalEventType] | None,
        date_from: datetime | None,
        date_to: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[AdaptationEventLogRecord, ...]:
        statement = (
            _base_query(
                school_id=school_id,
                class_id=class_id,
                student_id=student_id,
                lesson_id=lesson_id,
                event_types=event_types,
                date_from=date_from,
                date_to=date_to,
            )
            .order_by(SignalEvent.timestamp.desc(), SignalEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
        async with self._sessions() as session:
            rows = (await session.execute(statement)).all()
            records = [_record_from_row(row) for row in rows]
            return tuple(await _with_sections(session, rows, records))

    async def count(
        self,
        *,
        school_id: UUID,
        class_id: UUID | None,
        student_id: UUID | None,
        lesson_id: UUID | None,
        event_types: frozenset[SignalEventType] | None,
        date_from: datetime | None,
        date_to: datetime | None,
    ) -> int:
        statement = (
            _base_query(
                school_id=school_id,
                class_id=class_id,
                student_id=student_id,
                lesson_id=lesson_id,
                event_types=event_types,
                date_from=date_from,
                date_to=date_to,
            )
            .with_only_columns(func.count(SignalEvent.id))
            .order_by(None)
        )
        async with self._sessions() as session:
            return int(await session.scalar(statement) or 0)


def _base_query(
    *,
    school_id: UUID,
    class_id: UUID | None,
    student_id: UUID | None,
    lesson_id: UUID | None,
    event_types: frozenset[SignalEventType] | None,
    date_from: datetime | None,
    date_to: datetime | None,
) -> Select[tuple[SignalEvent, User, Lesson]]:
    statement = (
        select(SignalEvent, User, Lesson)
        .join(User, User.id == SignalEvent.student_id)
        .join(LessonSession, LessonSession.id == SignalEvent.session_id)
        .join(Lesson, Lesson.id == LessonSession.lesson_id)
        .where(
            User.school_id == school_id,
            # Never widen past the adaptation set, whatever is asked for: a
            # filter is a narrowing of this log, not a way into every signal
            # the product records about a child.
            SignalEvent.event_type.in_(
                ADAPTATION_EVENT_TYPES & event_types if event_types else ADAPTATION_EVENT_TYPES
            ),
        )
    )
    if class_id is not None:
        statement = statement.join(
            StudentClassEnrollment,
            StudentClassEnrollment.student_id == User.id,
        ).join(Class, Class.id == StudentClassEnrollment.class_id)
        statement = statement.where(
            StudentClassEnrollment.class_id == class_id,
            Class.school_id == school_id,
        )
    if student_id is not None:
        statement = statement.where(SignalEvent.student_id == student_id)
    if lesson_id is not None:
        statement = statement.where(LessonSession.lesson_id == lesson_id)
    if date_from is not None:
        statement = statement.where(SignalEvent.timestamp >= date_from)
    if date_to is not None:
        statement = statement.where(SignalEvent.timestamp <= date_to)
    return statement


#: The event_data keys a signal names its format under, most specific first.
_FORMAT_KEYS = ("toModality", "suggestedModality", "modality", "currentModality")


async def _with_sections(
    session: AsyncSession,
    rows: Sequence[Any],
    records: list[AdaptationEventLogRecord],
) -> list[AdaptationEventLogRecord]:
    """S95: name each row's section, its objective, and the format."""

    from dataclasses import replace

    from nevo.content_parsing.concept_names import readable_concept_name
    from nevo.db.models.content import LessonSegment
    from nevo.db.models.frontend_support import Concept

    lesson_ids = {lesson.id for _, _, lesson in rows}
    segments = (
        list(
            await session.scalars(
                select(LessonSegment).where(LessonSegment.lesson_id.in_(lesson_ids))
            )
        )
        if lesson_ids
        else []
    )
    by_ref: dict[tuple[UUID, str], LessonSegment] = {}
    for segment in segments:
        by_ref[(segment.lesson_id, str(segment.id))] = segment
        by_ref[(segment.lesson_id, str(segment.segment_key))] = segment
    concept_ids = {segment.concept_id for segment in segments if segment.concept_id}
    concepts = (
        {
            row.id: row.name
            for row in await session.scalars(select(Concept).where(Concept.id.in_(concept_ids)))
        }
        if concept_ids
        else {}
    )
    result = []
    for (event, _, lesson), record in zip(rows, records, strict=True):
        data = event.event_data or {}
        ref = data.get("segmentId") or data.get("segmentKey")
        found = by_ref.get((lesson.id, str(ref))) if ref else None
        concept = concepts.get(found.concept_id) if found and found.concept_id else None
        result.append(
            replace(
                record,
                segment_id=found.id if found else None,
                segment_title=found.title if found else None,
                objective=readable_concept_name(concept) if concept else None,
                format=next((str(data[key]) for key in _FORMAT_KEYS if data.get(key)), None),
            )
        )
    return result


def _record_from_row(row) -> AdaptationEventLogRecord:
    event, student, lesson = row
    event_data = event.event_data or {}
    before, after = adaptation_before_after(event.event_type, event_data)
    return AdaptationEventLogRecord(
        id=event.id,
        student_id=student.id,
        student_first_name=student.first_name or "Student",
        lesson_id=lesson.id,
        lesson_title=lesson.title,
        timestamp=event.timestamp,
        trigger=trigger_plain_language(event.event_type, event_data),
        adaptation=adaptation_plain_language(event.event_type, event_data),
        event_type=event.event_type.value,
        before=before,
        after=after,
    )
