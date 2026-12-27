"""The four reports a school exports (D09, S94), as tables of plain words.

Totals by class, never a child. A class too small for a figure to describe
the group keeps its row and carries the words in place of the figure.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import Class, ConsentRecord, StudentClassEnrollment, User
from nevo.db.models.attention_flag import AttentionFlag, Escalation
from nevo.db.models.signal_event import LessonSession
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType, UserRole, UserStatus
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus
from nevo.transformation_metrics.service import REPORTING_FLOOR, WITHHELD_LABEL

NO_CLASS = "No class"


@dataclass(frozen=True, slots=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Period:
    since: datetime
    until: datetime


async def _classes(session: AsyncSession, school_id: UUID) -> list[Class]:
    return list(
        await session.scalars(
            select(Class)
            .where(Class.school_id == school_id, Class.archived_at.is_(None))
            .order_by(Class.name, Class.id)
        )
    )


async def _learners(session: AsyncSession, school_id: UUID) -> dict[UUID, UUID | None]:
    """Everyone on the roster, and the class each is in."""

    rows = await session.execute(
        select(User.id, Class.id)
        .outerjoin(StudentClassEnrollment, StudentClassEnrollment.student_id == User.id)
        .outerjoin(
            Class, (Class.id == StudentClassEnrollment.class_id) & Class.archived_at.is_(None)
        )
        .where(
            User.school_id == school_id,
            User.role == UserRole.STUDENT,
            User.status.in_([UserStatus.ACTIVE, UserStatus.INVITED]),
        )
    )
    held: dict[UUID, UUID | None] = {}
    for student, class_id in rows:
        held[student] = held.get(student) or class_id
    return held


async def enrolment(session: AsyncSession, school_id: UUID, period: Period) -> Table:
    """Students by class and year, with where their consent stands today."""

    learners = await _learners(session, school_id)
    consent: dict[UUID, ConsentStatus] = {
        student: ConsentStatus(status)
        for student, status in await session.execute(
            select(ConsentRecord.subject_user_id, ConsentRecord.status)
            .join(User, User.id == ConsentRecord.subject_user_id)
            .where(
                User.school_id == school_id,
                ConsentRecord.consent_type == ConsentType.DATA_PROCESSING,
            )
        )
    }
    stages = (
        ConsentStatus.CONFIRMED,
        ConsentStatus.PENDING,
        ConsentStatus.NOT_SENT,
        ConsentStatus.WITHDRAWN,
    )

    def row(name: str, year: str, students: list[UUID]) -> tuple[str, ...]:
        held = [consent.get(student, ConsentStatus.NOT_SENT) for student in students]
        return (name, year, str(len(students)), *(str(held.count(stage)) for stage in stages))

    rows = [
        row(item.name, item.year_group or "", [s for s, c in learners.items() if c == item.id])
        for item in await _classes(session, school_id)
    ]
    placeless = [student for student, class_id in learners.items() if class_id is None]
    if placeless:
        rows.append(row(NO_CLASS, "", placeless))
    rows.append(row("Whole school", "", list(learners)))
    return Table(
        (
            "Class",
            "Year group",
            "Students",
            "Consent confirmed",
            "Consent waiting",
            "Consent not asked",
            "Consent withdrawn",
        ),
        rows,
    )


def _total(classes: Sequence[Class], learners: dict[UUID, UUID | None]) -> tuple[str, list[UUID]]:
    """Who the last row covers, and its name.

    The whole school, unless the learners whose figures are not shown (a small
    class, or no class) are few enough that taking the rows above from the
    total would give theirs. Then it covers the classes shown and says so.
    """

    shown = {
        item.id
        for item in classes
        if sum(c == item.id for c in learners.values()) >= REPORTING_FLOOR
    }
    reported = [student for student, class_id in learners.items() if class_id in shown]
    if 0 < len(learners) - len(reported) < REPORTING_FLOOR:
        return "Classes reported above", reported
    return "Whole school", list(learners)


async def _sessions(
    session: AsyncSession, school_id: UUID, period: Period
) -> list[tuple[UUID, bool]]:
    rows = await session.execute(
        select(LessonSession.student_id, LessonSession.completion_status)
        .join(User, User.id == LessonSession.student_id)
        .where(
            User.school_id == school_id,
            LessonSession.started_at >= period.since,
            LessonSession.started_at < period.until,
        )
    )
    return [(student, state == LessonCompletionStatus.COMPLETED) for student, state in rows]


def _share(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else ""


async def engagement(session: AsyncSession, school_id: UUID, period: Period) -> Table:
    """How actively each class has used Nevo in the period."""

    classes = await _classes(session, school_id)
    learners = await _learners(session, school_id)
    opened: dict[UUID, int] = {}
    for student, _ in await _sessions(session, school_id, period):
        opened[student] = opened.get(student, 0) + 1
    teachers: dict[UUID, list[str]] = {}
    for class_id, first, last in await session.execute(
        select(TeacherClassAssignment.class_id, User.first_name, User.last_name)
        .join(User, User.id == TeacherClassAssignment.teacher_id)
        .where(
            TeacherClassAssignment.school_id == school_id,
            TeacherClassAssignment.removed_at.is_(None),
        )
        .distinct()
        .order_by(User.first_name, User.last_name)
    ):
        teachers.setdefault(class_id, []).append(" ".join(p for p in (first, last) if p))

    def row(name: str, taught_by: str, students: list[UUID]) -> tuple[str, ...]:
        if len(students) < REPORTING_FLOOR:
            return (name, taught_by, *[WITHHELD_LABEL] * 3)
        active = sum(1 for student in students if student in opened)
        lessons = sum(opened.get(student, 0) for student in students)
        return (
            name,
            taught_by,
            _share(active, len(students)),
            str(lessons),
            f"{lessons / len(students):.1f}",
        )

    rows = [
        row(
            item.name,
            ", ".join(teachers.get(item.id, [])),
            [s for s, c in learners.items() if c == item.id],
        )
        for item in classes
    ]
    name, covered = _total(classes, learners)
    rows.append(row(name, "", covered))
    return Table(
        (
            "Class",
            "Teachers",
            "Students who opened a lesson",
            "Lessons opened",
            "Lessons per student",
        ),
        rows,
    )


async def class_activity(session: AsyncSession, school_id: UUID, period: Period) -> Table:
    """Lessons run and finished, by class."""

    classes = await _classes(session, school_id)
    learners = await _learners(session, school_id)
    sessions = await _sessions(session, school_id, period)

    def row(name: str, year: str, students: set[UUID]) -> tuple[str, ...]:
        if len(students) < REPORTING_FLOOR:
            return (name, year, *[WITHHELD_LABEL] * 3)
        done = [finished for student, finished in sessions if student in students]
        return (name, year, str(len(done)), str(sum(done)), _share(sum(done), len(done)))

    rows = [
        row(item.name, item.year_group or "", {s for s, c in learners.items() if c == item.id})
        for item in classes
    ]
    name, covered = _total(classes, learners)
    rows.append(row(name, "", set(covered)))
    return Table(("Class", "Year group", "Lessons run", "Finished", "Completion"), rows)


async def learning_support(session: AsyncSession, school_id: UUID, period: Period) -> Table:
    """Counts only: no child, and no class."""

    async def count(model: Any, when: Any, *also: Any) -> str:
        return str(
            await session.scalar(
                select(func.count(model.id))
                .join(User, User.id == model.student_id)
                .where(User.school_id == school_id, when >= period.since, when < period.until)
                .where(*also)
            )
            or 0
        )

    raised, open_now = AttentionFlag.generated_at, AttentionFlag.resolved_at.is_(None)
    return Table(
        ("", "Total"),
        [
            ("Concerns Nevo raised", await count(AttentionFlag, raised)),
            ("Of those, still open", await count(AttentionFlag, raised, open_now)),
            ("Escalations from teachers", await count(Escalation, Escalation.generated_at)),
        ],
    )


@dataclass(frozen=True, slots=True)
class Report:
    key: str
    name: str
    description: str
    build: Callable[[AsyncSession, UUID, Period], Awaitable[Table]]


#: The design's names and words (D09).
REPORTS: Sequence[Report] = (
    Report(
        "enrolment",
        "Enrollment summary",
        "Students by class and year, with consent-status totals.",
        enrolment,
    ),
    Report(
        "engagement",
        "Engagement summary",
        "How actively classes and teachers have used Nevo this term.",
        engagement,
    ),
    Report(
        "class-activity",
        "Class activity",
        "Lessons run and completion by class, term to date.",
        class_activity,
    ),
    Report(
        "learning-support",
        "Learning support summary",
        "Counts of escalations and flags - totals only, no individual detail.",
        learning_support,
    ),
)


def as_csv(table: Table) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(table.columns)
    # A name a spreadsheet would run as a formula is written as text.
    writer.writerows(
        [f"'{cell}" if cell[:1] in {"=", "+", "-", "@"} else cell for cell in row]
        for row in table.rows
    )
    return "\ufeff" + out.getvalue()


def as_lines(table: Table) -> list[str]:
    """The same table for a printed page: each row, then its figures by name."""

    lines: list[str] = []
    for row in table.rows:
        lines.append(row[0])
        lines.extend(
            f"    {column or 'Total'}: {cell}"
            for column, cell in zip(table.columns[1:], row[1:], strict=True)
            if cell
        )
        lines.append("")
    return lines
