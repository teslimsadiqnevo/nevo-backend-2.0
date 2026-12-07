"""A school's subject list, and who teaches what on it.

Moved out of `nevo.api.subjects` verbatim (logic unchanged).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.subject import (
    CanonicalSubject,
    ClassSubject,
    SchoolSubject,
    SubjectSpellingQuestion,
    TeacherSubject,
)
from nevo.domain.subjects.vocabulary import SpellingAnswer, SubjectOrigin, SubjectReviewState
from nevo.subjects.resolution import display_names, ensure


class SubjectsError(Exception):
    pass


class SchoolContextRequired(SubjectsError):
    pass


class QuestionNotFound(SubjectsError):
    pass


class QuestionAlreadyAnswered(SubjectsError):
    pass


class TeacherNotFound(SubjectsError):
    pass


class SubjectInUseByAssignment(SubjectsError):
    pass


def school_of(user: User) -> UUID:
    if user.school_id is None:
        raise SchoolContextRequired()
    return user.school_id


@dataclass
class SpellingQuestionRow:
    id: UUID
    kept_name: str
    other_name: str
    question: str


async def _kept_names(
    session: AsyncSession, rows: list[SubjectSpellingQuestion]
) -> dict[UUID, str]:
    """The surviving spelling of each pair, in one query rather than one each."""

    if not rows:
        return {}
    found = await session.execute(
        select(SchoolSubject.id, SchoolSubject.name).where(
            SchoolSubject.id.in_([row.kept_subject_id for row in rows])
        )
    )
    return dict(found.all())  # type: ignore[arg-type]


async def spelling_questions(session: AsyncSession, school_id: UUID) -> list[SpellingQuestionRow]:
    """Every pair of spellings still waiting on an answer, listed together."""

    rows = list(
        await session.scalars(
            select(SubjectSpellingQuestion)
            .where(
                SubjectSpellingQuestion.school_id == school_id,
                SubjectSpellingQuestion.answer == SpellingAnswer.UNANSWERED,
            )
            .order_by(SubjectSpellingQuestion.created_at)
        )
    )
    kept = await _kept_names(session, rows)
    return [
        SpellingQuestionRow(
            id=row.id,
            kept_name=kept.get(row.kept_subject_id, row.other_label),
            other_name=row.other_label,
            question=(
                f"{kept.get(row.kept_subject_id, row.other_label)} and "
                f"{row.other_label} - same subject or different?"
            ),
        )
        for row in rows
    ]


async def referenced(session: AsyncSession, subject_ids: list[UUID]) -> set[UUID]:
    """Subjects something already points at, so a screen does not offer to remove them."""

    if not subject_ids:
        return set()
    used: set[UUID] = set()
    for table in (ClassSubject, TeacherSubject):
        rows = await session.execute(
            select(table.school_subject_id).where(table.school_subject_id.in_(subject_ids))
        )
        used.update(row[0] for row in rows)
    return used


async def answer_spelling_question(
    session: AsyncSession, actor: User, question_id: UUID, *, same: bool
) -> list[SchoolSubject]:
    """Settle one pair, and return the subjects it left behind.

    "Same" lets the fold stand: one subject, the fuller spelling surviving.
    "Different" splits the other spelling back out as the school's own row,
    keeping both labels exactly as the school wrote them. Nothing already
    recorded against the kept row moves, because records reference the row
    and not the words.
    """

    school_id = school_of(actor)
    question = await session.get(SubjectSpellingQuestion, question_id)
    if question is None or question.school_id != school_id:
        raise QuestionNotFound()
    if question.answer is not SpellingAnswer.UNANSWERED:
        raise QuestionAlreadyAnswered()
    subjects = [question.kept_subject_id]
    question.answer = SpellingAnswer.SAME if same else SpellingAnswer.DIFFERENT
    question.answered_at = datetime.now(UTC)
    if not same:
        split = SchoolSubject(
            school_id=school_id,
            name=question.other_label,
            normalised_name=question.normalised_other,
            origin=SubjectOrigin.SCHOOL,
            # The school's own words, kept as the school's own words. This is
            # not a near-duplicate to be reviewed - they have just told us it
            # is a subject in its own right.
            review_state=SubjectReviewState.KEPT,
            created_by_user_id=actor.id,
        )
        session.add(split)
        await session.flush()
        question.split_subject_id = split.id
        subjects.append(split.id)
    await session.commit()
    rows = list(await session.scalars(select(SchoolSubject).where(SchoolSubject.id.in_(subjects))))
    return sorted(rows, key=lambda row: row.name)


async def canonical_list(session: AsyncSession) -> list[CanonicalSubject]:
    return list(
        await session.scalars(select(CanonicalSubject).order_by(CanonicalSubject.display_name))
    )


async def school_list(session: AsyncSession, school_id: UUID) -> list[SchoolSubject]:
    return list(
        await session.scalars(
            select(SchoolSubject)
            .where(SchoolSubject.school_id == school_id)
            .order_by(SchoolSubject.name)
        )
    )


async def add_subject(session: AsyncSession, actor: User, name: str) -> SchoolSubject:
    """Put a subject on this school's list.

    A name matching one of Nevo's becomes that canonical subject for this
    school. Anything else becomes the school's own, pending review, and
    behaves identically everywhere else.
    """

    subject = await ensure(
        session,
        school_id=school_of(actor),
        typed=name,
        created_by_user_id=actor.id,
    )
    await session.commit()
    return subject


async def teacher_for_school(session: AsyncSession, school_id: UUID, teacher_id: UUID) -> User:
    from nevo.api.product_common import can_be_class_teacher

    teacher = await session.get(User, teacher_id)
    if (
        teacher is None
        or teacher.school_id != school_id
        or not await can_be_class_teacher(session, teacher)
    ):
        raise TeacherNotFound()
    return teacher


async def _assigned_with(
    session: AsyncSession, *, teacher_id: UUID, school_subject_id: UUID
) -> bool:
    from nevo.db.models.teacher_assignment import TeacherClassAssignment

    found = await session.scalar(
        select(TeacherClassAssignment.id).where(
            TeacherClassAssignment.teacher_id == teacher_id,
            TeacherClassAssignment.school_subject_id == school_subject_id,
            TeacherClassAssignment.removed_at.is_(None),
        )
    )
    return found is not None


async def set_teacher_subjects(
    session: AsyncSession, actor: User, teacher_id: UUID, typed_names: list[str]
) -> list[SchoolSubject]:
    """What this person teaches. Not where they teach it.

    Replaces the list rather than adding to it, for the same reason a class's
    does: a list somebody cannot remove from is not a list they control.
    Removing a subject a teacher is still assigned to is refused, because that
    would leave an assignment naming a subject its teacher does not hold.
    """

    school_id = school_of(actor)
    await teacher_for_school(session, school_id, teacher_id)

    wanted: set[UUID] = set()
    for typed in typed_names:
        subject = await ensure(
            session, school_id=school_id, typed=typed, created_by_user_id=actor.id
        )
        wanted.add(subject.id)
    held = {
        row[0]
        for row in await session.execute(
            select(TeacherSubject.school_subject_id).where(TeacherSubject.teacher_id == teacher_id)
        )
    }
    for subject_id in held - wanted:
        if await _assigned_with(session, teacher_id=teacher_id, school_subject_id=subject_id):
            raise SubjectInUseByAssignment()
        await session.execute(
            delete(TeacherSubject).where(
                TeacherSubject.teacher_id == teacher_id,
                TeacherSubject.school_subject_id == subject_id,
            )
        )
    for subject_id in wanted - held:
        session.add(TeacherSubject(teacher_id=teacher_id, school_subject_id=subject_id))
    await session.commit()

    return await teacher_subjects(session, teacher_id)


async def teacher_subjects(session: AsyncSession, teacher_id: UUID) -> list[SchoolSubject]:
    return list(
        await session.scalars(
            select(SchoolSubject)
            .join(TeacherSubject, TeacherSubject.school_subject_id == SchoolSubject.id)
            .where(TeacherSubject.teacher_id == teacher_id)
            .order_by(SchoolSubject.name)
        )
    )


async def add_teacher_subject(
    session: AsyncSession, actor: User, teacher_id: UUID, name: str
) -> None:
    """Append one subject without replacing the teacher's existing list."""
    school_id = school_of(actor)
    await teacher_for_school(session, school_id, teacher_id)
    subject = await ensure(
        session,
        school_id=school_id,
        typed=name,
        created_by_user_id=actor.id,
    )
    existing = await session.scalar(
        select(TeacherSubject).where(
            TeacherSubject.teacher_id == teacher_id,
            TeacherSubject.school_subject_id == subject.id,
        )
    )
    if existing is None:
        session.add(TeacherSubject(teacher_id=teacher_id, school_subject_id=subject.id))
        await session.commit()


async def names_and_usage(
    session: AsyncSession, rows: list[SchoolSubject]
) -> tuple[dict[UUID, str], set[UUID]]:
    names = await display_names(session, [row.id for row in rows])
    used = await referenced(session, [row.id for row in rows])
    return names, used
