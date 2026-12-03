from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from nevo.api.auth import PrincipalDependency
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor, require_student_access
from nevo.db.models.account import User
from nevo.db.models.auth import AuthAuditEvent
from nevo.db.models.mastery import StudentConceptScheduling
from nevo.domain.scheduler.entities import ConceptSchedule, ReviewResult
from nevo.scheduler.service import FsrsSchedulerService

router = APIRouter(prefix="/api/scheduler", tags=["scheduler"])


class ConceptScheduleResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID = Field(alias="studentId")
    concept_id: UUID = Field(alias="conceptId")
    stability: float | None
    difficulty: float | None
    retrievability: float | None
    last_review: datetime = Field(alias="lastReview")
    review_count: int = Field(alias="reviewCount")
    next_review_due: datetime = Field(alias="nextReviewDue")
    lesson_id: UUID | None = Field(default=None, alias="lessonId")

    @classmethod
    def from_schedule(
        cls, schedule: ConceptSchedule, *, lesson_id: UUID | None = None
    ) -> "ConceptScheduleResponse":
        return cls(
            student_id=schedule.student_id,
            concept_id=schedule.concept_id,
            stability=round(schedule.stability, 6),
            difficulty=round(schedule.difficulty, 6),
            retrievability=round(schedule.retrievability, 6),
            last_review=schedule.last_review,
            review_count=schedule.review_count,
            next_review_due=schedule.next_review_due,
            lesson_id=lesson_id if lesson_id is not None else schedule.lesson_id,
        )

    def for_student(self):
        return self.model_copy(
            update={"stability": None, "difficulty": None, "retrievability": None}
        )


class ReviewOutcome(StrEnum):
    """How a review actually went.

    ``recallSuccessful`` alone made the client decide what "all right first
    time" meant, which is the client deciding a measure. These four are what
    the screen can observe; whether each counts as recall is decided here.
    """

    #: Right, unaided, first attempt. The only one that means untroubled
    #: recall, and the only one that lengthens the interval.
    FIRST_TIME = "first_time"
    #: Right, but a hint was used getting there.
    AFTER_HINT = "after_hint"
    #: Right on a second attempt.
    SECOND_ATTEMPT = "second_attempt"
    #: Not recalled.
    NOT_RECALLED = "not_recalled"


#: Which outcomes count as the concept having been recalled. A hint or a
#: second attempt is a pass for the lesson and not for the scheduler: a child
#: who needed help remembering needs to see it again sooner, not later.
RECALLED = frozenset({ReviewOutcome.FIRST_TIME})


class RecordReviewRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID = Field(alias="studentId")
    concept_id: UUID = Field(alias="conceptId")
    #: Compatibility staff recording; student outcomes come from stored answers.
    outcome: ReviewOutcome | None = None
    #: The older shape, still accepted so nothing in flight breaks. Ignored
    #: when ``outcome`` is sent.
    recall_successful: bool | None = Field(default=None, alias="recallSuccessful")
    reviewed_at: datetime | None = Field(default=None, alias="reviewedAt")
    session_id: UUID | None = Field(
        default=None,
        alias="sessionId",
        description=(
            "Completed session with marked evidence. "
            "Student outcomes and time are derived server-side."
        ),
    )

    @model_validator(mode="after")
    def one_of_the_two(self) -> "RecordReviewRequest":
        if self.outcome is None and self.recall_successful is None and self.session_id is None:
            raise ValueError("Send sessionId, outcome, or recallSuccessful.")
        return self

    @property
    def recalled(self) -> bool:
        """Whether this counts as recall, decided here and not on the device."""

        if self.outcome is not None:
            return self.outcome in RECALLED
        return bool(self.recall_successful)


class RecordReviewResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    schedule: ConceptScheduleResponse
    recall_successful: bool | None = Field(alias="recallSuccessful")
    #: Echoed back so a client can see which outcome the server scored, rather
    #: than inferring it from the bool.
    outcome: ReviewOutcome | None = None
    #: The level of the concept this review went over (S49), in the mastery
    #: read's names. The lowest when the sitting's checks spanned several,
    #: since a return is pitched at the lowest level not yet reached. Null
    #: when its checks carry no level, and on a staff-recorded review.
    level: Literal["knowing_and_understanding", "application", "analysis_and_evaluation"] | None = (
        None
    )

    @classmethod
    def from_result(
        cls, result: ReviewResult, outcome: ReviewOutcome | None = None
    ) -> "RecordReviewResponse":
        return cls(
            schedule=ConceptScheduleResponse.from_schedule(result.schedule),
            recall_successful=result.recall_successful,
            outcome=outcome,
        )


class RefreshSchedulesResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    refreshed_count: int = Field(alias="refreshedCount")


class DueNowRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    reason: str = Field(min_length=8, max_length=240)


@router.post(
    "/test/students/{student_id}/concepts/{concept_id}/due-now",
    response_model=ConceptScheduleResponse,
)
async def make_test_return_due_now(
    student_id: UUID,
    concept_id: UUID,
    payload: DueNowRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> ConceptScheduleResponse:
    actor = await require_school_actor(session, principal, roles={"senco_admin", "other_admin"})
    student = await session.get(User, student_id)
    if (
        student is None
        or student.school_id != actor.school_id
        or not (student.email or "").casefold().endswith("@e2e.example.com")
    ):
        raise HTTPException(404, detail={"code": "test_student_not_found"})
    schedule = await session.scalar(
        select(StudentConceptScheduling)
        .where(
            StudentConceptScheduling.student_id == student_id,
            StudentConceptScheduling.concept_id == concept_id,
        )
        .with_for_update()
    )
    if schedule is None:
        raise HTTPException(404, detail={"code": "concept_schedule_not_found"})
    previous_due = schedule.next_review_due
    now = datetime.now(UTC)
    schedule.next_review_due = now
    session.add(
        AuthAuditEvent(
            event_type="test_return_due_now",
            user_id=actor.id,
            details={
                "studentId": str(student_id),
                "conceptId": str(concept_id),
                "previousDue": previous_due.isoformat(),
                "reason": payload.reason,
            },
        )
    )
    await session.commit()
    return ConceptScheduleResponse(
        student_id=student_id,
        concept_id=concept_id,
        stability=schedule.stability,
        difficulty=schedule.difficulty,
        retrievability=None,
        last_review=schedule.last_review,
        review_count=schedule.review_count,
        next_review_due=now,
    )


def get_scheduler_service(request: Request) -> FsrsSchedulerService:
    service = getattr(request.app.state, "scheduler_service", None)
    if not isinstance(service, FsrsSchedulerService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Review scheduling is temporarily unavailable.",
            },
        )
    return service


SchedulerDependency = Annotated[FsrsSchedulerService, Depends(get_scheduler_service)]


@router.get(
    "/due-reviews/{student_id}",
    response_model=list[ConceptScheduleResponse],
)
async def due_reviews(
    student_id: UUID,
    principal: PrincipalDependency,
    service: SchedulerDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> list[ConceptScheduleResponse]:
    await require_student_access(session, principal, student_id)
    schedules = await service.due_reviews(student_id=student_id)
    responses = [ConceptScheduleResponse.from_schedule(schedule) for schedule in schedules]
    return [row.for_student() for row in responses] if principal.role == "student" else responses


async def _level_reviewed(
    session: DatabaseSession, sitting_id: UUID, concept_id: UUID
) -> Literal["knowing_and_understanding", "application", "analysis_and_evaluation"] | None:
    """The level the sitting's marked checks on this concept were set at."""

    from nevo.db.models.product import LessonQuestionAttempt
    from nevo.mastery.read import _FROM_ENGINE, LEVELS

    snapshots = await session.scalars(
        select(LessonQuestionAttempt.question_snapshot).where(
            LessonQuestionAttempt.session_id == sitting_id,
            LessonQuestionAttempt.correct.is_not(None),
            LessonQuestionAttempt.question_snapshot["conceptId"].astext == str(concept_id),
        )
    )
    found = {
        _FROM_ENGINE[str(level)]
        for snapshot in snapshots
        if (level := (snapshot or {}).get("masteryLevel")) in _FROM_ENGINE
    }
    return next((level for level in LEVELS if level in found), None)


@router.post("/record-review", response_model=RecordReviewResponse)
async def record_review(
    payload: RecordReviewRequest,
    principal: PrincipalDependency,
    service: SchedulerDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> RecordReviewResponse:
    await require_student_access(session, principal, payload.student_id)
    if principal.role == "student":
        from nevo.db.models.product import LessonQuestionAttempt
        from nevo.db.models.signal_event import LessonSession
        from nevo.intelligence.reviews import record_session_reviews

        query = (
            select(LessonSession)
            .join(LessonQuestionAttempt, LessonQuestionAttempt.session_id == LessonSession.id)
            .where(
                LessonSession.student_id == principal.user_id,
                LessonSession.completion_status == "completed",
                LessonQuestionAttempt.question_snapshot["conceptId"].astext
                == str(payload.concept_id),
            )
        )
        if payload.session_id:
            query = query.where(LessonSession.id == payload.session_id)
        sitting = await session.scalar(query.order_by(LessonSession.ended_at.desc()).limit(1))
        if sitting is None:
            raise HTTPException(
                409,
                detail={
                    "code": "review_evidence_required",
                    "message": "Complete the review before recording its outcome.",
                },
            )
        results = await record_session_reviews(session, principal.user_id, sitting.id)
        evidence = results.get(payload.concept_id)
        if evidence is None:
            raise HTTPException(
                409,
                detail={
                    "code": "review_evidence_required",
                    "message": "There are no marked answers for this concept.",
                },
            )
        level = await _level_reviewed(session, sitting.id, payload.concept_id)
        await session.commit()
        return RecordReviewResponse(
            schedule=ConceptScheduleResponse.model_validate(
                evidence.schedule_snapshot
            ).for_student(),
            recall_successful=None,
            outcome=None,
            level=level,
        )
    reviewed_at = payload.reviewed_at
    if reviewed_at is not None and reviewed_at.tzinfo is None:
        reviewed_at = reviewed_at.replace(tzinfo=UTC)
    result = await service.record_review(
        student_id=payload.student_id,
        concept_id=payload.concept_id,
        # Scored from the outcome here rather than taken as a bool from the
        # device, so "all right first time" means one thing everywhere.
        recall_successful=payload.recalled,
        reviewed_at=reviewed_at,
    )
    return RecordReviewResponse.from_result(result, payload.outcome)


@router.post("/refresh-due-dates", response_model=RefreshSchedulesResponse)
async def refresh_due_dates(
    principal: PrincipalDependency,
    service: SchedulerDependency,
    session: DatabaseSession,
) -> RefreshSchedulesResponse:
    await require_school_actor(session, principal, roles={"teacher", "senco_admin", "other_admin"})
    schedules = await service.refresh_all_due_dates()
    return RefreshSchedulesResponse(refreshed_count=len(schedules))
