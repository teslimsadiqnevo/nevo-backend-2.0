"""Record a typed (no-camera) paper-work submission and mark it.

Moved out of `nevo.api.paper_work` verbatim (logic unchanged, transaction
boundary unchanged: the caller still issues the one `session.commit()` at the
end - this module flushes but never commits on its own, same as the router
did). No photo or image is ever handled here: a photo is read in
`nevo.paper_work.photo` and only the lines read from it arrive, marked
exactly as typed lines are. ADR 0009: nothing here may persist an image.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.lesson_contracts import marking_key_version
from nevo.api.lesson_review import approved_check_ids
from nevo.content_parsing.answers import answer_matches
from nevo.db.models.account import User
from nevo.db.models.content import LessonSegment
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.db.models.product import LessonQuestionAttempt
from nevo.db.models.signal_event import LessonSession


class PaperWorkError(Exception):
    pass


class LessonWorkNotFound(PaperWorkError):
    pass


class SubmissionConflict(PaperWorkError):
    pass


class StepsNotApproved(PaperWorkError):
    pass


class StepsUnmarkable(PaperWorkError):
    pass


class StepsOutOfOrder(PaperWorkError):
    pass


def matched(row: PaperWorkEvidence) -> bool:
    """Every step matched. A check with no photo has no steps, and is not done."""
    return bool(row.marks) and all(mark["matched"] for mark in row.marks)


async def _record_check_pass(
    session: AsyncSession,
    student: User,
    sitting: LessonSession,
    segment: LessonSegment,
    question: dict[str, object],
    row: PaperWorkEvidence,
) -> None:
    """The matched paper work is the check's pass, recorded as the check's attempt.

    The same record an online answer makes, marked here, so the comprehension
    gate, the help ladder and mastery treat it as they treat a correct
    answer. The attempt does not repeat the typed answers: the attempt's answer
    names the paper-work evidence it rests on instead.
    """

    from nevo.intelligence.comprehension import note_attempt
    from nevo.intelligence.learning_runtime import apply_marked_attempt

    attempt_number = int(
        await session.scalar(
            select(func.coalesce(func.max(LessonQuestionAttempt.attempt_number), 0) + 1).where(
                LessonQuestionAttempt.session_id == sitting.id,
                LessonQuestionAttempt.question_id == row.question_id,
            )
        )
        or 1
    )
    attempt = LessonQuestionAttempt(
        student_id=student.id,
        lesson_id=sitting.lesson_id,
        session_id=sitting.id,
        question_id=row.question_id,
        segment_id=segment.id,
        source="checkpoint",
        attempt_number=attempt_number,
        question_snapshot={**question, "answeredOn": "typed_paper_work"},
        answer={"typedPaperWorkEvidenceId": str(row.id)},
        marking_key_version=marking_key_version(question),
        server_verified_at=datetime.now(UTC),
        correct=True,
        hint_count=0,
    )
    session.add(attempt)
    await session.flush()
    if not question.get("isMiniStep"):
        await note_attempt(session, sitting, segment, attempt)
    await apply_marked_attempt(session, student, attempt)


async def submit_typed_paper_work(
    session: AsyncSession,
    student: User,
    *,
    lesson_id: UUID,
    session_id: UUID,
    segment_id: UUID,
    question_id: str,
    client_submission_id: UUID | None,
    steps: list[tuple[str, object]],
    source: str = "typed_no_camera",
) -> PaperWorkEvidence:
    """Mark a typed submission against the approved steps, and record it.

    ``steps`` is ``[(step_id, answer), ...]`` in the order submitted. Returns
    the persisted row; the caller still does the final `session.commit()` and
    `session.refresh()`, exactly as before this was moved.
    """

    found = await _checked_question(
        session,
        student,
        lesson_id=lesson_id,
        session_id=session_id,
        segment_id=segment_id,
        question_id=question_id,
        client_submission_id=client_submission_id,
    )
    if isinstance(found, PaperWorkEvidence):
        return found
    sitting, segment, question, expected = found
    expected_ids = [str(step.get("id")) for step in expected]
    submitted_ids = [step_id for step_id, _ in steps]
    if submitted_ids != expected_ids:
        raise StepsOutOfOrder()
    # S138: the teacher's read draws each step as the child wrote it, beside
    # the expected line, so the mark keeps both. Typed text only, like an
    # online answer; a photo is still never stored (ADR 0009).
    expected_steps = cast(list[dict[str, Any]], expected)
    marks = [
        {
            "stepId": step_id,
            "matched": answer_matches(answer, expected_steps[index]) is True,
            "written": str(answer),
            "prompt": expected_steps[index].get("prompt"),
            "expected": str(expected_steps[index].get("answerKey")),
        }
        for index, (step_id, answer) in enumerate(steps)
    ]
    row = PaperWorkEvidence(
        student_id=student.id,
        session_id=sitting.id,
        lesson_id=lesson_id,
        segment_id=segment.id,
        question_id=question_id,
        client_submission_id=client_submission_id,
        marks=marks,
        source=source,
    )
    session.add(row)
    await session.flush()
    if matched(row) and question is not None:
        await _record_check_pass(session, student, sitting, segment, question, row)
    return row


async def _checked_question(
    session: AsyncSession,
    student: User,
    *,
    lesson_id: UUID,
    session_id: UUID,
    segment_id: UUID,
    question_id: str,
    client_submission_id: UUID | None,
) -> PaperWorkEvidence | tuple[LessonSession, LessonSegment, dict[str, Any], list[Any]]:
    """The checks every paper-work route makes before anything is marked.

    Returns the earlier row for a repeated client submission, else the
    sitting, the segment, the question and its approved steps.
    """
    sitting = await session.get(LessonSession, session_id)
    segment = await session.get(LessonSegment, segment_id)
    if (
        sitting is None
        or sitting.student_id != student.id
        or sitting.lesson_id != lesson_id
        or sitting.ended_at is not None
        or segment is None
        or segment.lesson_id != lesson_id
    ):
        raise LessonWorkNotFound()
    if client_submission_id:
        existing = await session.scalar(
            select(PaperWorkEvidence).where(
                PaperWorkEvidence.client_submission_id == client_submission_id,
            )
        )
        if existing is not None:
            if (
                existing.student_id != student.id
                or existing.session_id != sitting.id
                or existing.segment_id != segment.id
                or existing.question_id != question_id
            ):
                raise SubmissionConflict()
            return existing
    from nevo.intelligence.comprehension import require_gate

    await require_gate(session, sitting, segment.sequence_order - 1)
    approved = await approved_check_ids(session, lesson_id)
    if (str(segment.id), question_id) not in approved:
        raise StepsNotApproved()
    question = next(
        (
            item
            for item in segment.comprehension_checkpoints or []
            if str(item.get("id")) == question_id
        ),
        None,
    )
    expected = question.get("guidedSteps") if question else None
    if not expected or question.get("guidedStepsReviewStatus") != "approved":
        raise StepsNotApproved()
    if any(step.get("answerKey") is None for step in expected):
        raise StepsUnmarkable()
    return sitting, segment, cast(dict[str, Any], question), cast(list[Any], expected)


async def photo_steps(
    session: AsyncSession, student: User, **where: Any
) -> PaperWorkEvidence | list[dict[str, Any]]:
    """The approved steps a photo is read against, or the earlier row."""
    found = await _checked_question(session, student, **where)
    if isinstance(found, PaperWorkEvidence):
        return found
    return cast(list[dict[str, Any]], found[3])


async def record_no_photo(session: AsyncSession, student: User, **where: Any) -> PaperWorkEvidence:
    """Lydia, 21 Dec: "Continue without it" is recorded as not completed.

    The row is a fact, no photo for this check, never a verdict that the
    child skipped. It has no marks, so it never counts as a pass.
    """
    found = await _checked_question(session, student, **where)
    if isinstance(found, PaperWorkEvidence):
        return found
    sitting, segment, _question, _expected = found
    row = PaperWorkEvidence(
        student_id=student.id,
        session_id=sitting.id,
        lesson_id=where["lesson_id"],
        segment_id=segment.id,
        question_id=where["question_id"],
        client_submission_id=where.get("client_submission_id"),
        marks=[],
        source="no_photo",
    )
    session.add(row)
    await session.flush()
    return row
