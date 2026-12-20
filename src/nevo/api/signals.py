from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.account_scope import AccountType
from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import public_consent_error
from nevo.api.dependencies import DatabaseSession
from nevo.api.privacy import validate_signal_privacy
from nevo.api.product_common import LESSON_WITHDRAWN_MESSAGE, lesson_withdrawal
from nevo.consent.errors import ConsentError
from nevo.db.models.account import User
from nevo.db.models.content import Lesson
from nevo.db.models.signal_event import LessonSession
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.signal_events.catalogue import SIGNAL_CONTRACTS
from nevo.domain.signal_events.entities import (
    LessonSessionSnapshot,
    SignalEventDraft,
    SignalIngestionBatch,
    SignalIngestionReceipt,
)
from nevo.domain.signal_events.vocabulary import (
    LessonCompletionStatus,
    SignalEventType,
)
from nevo.intelligence.away_time import active_response_ms
from nevo.intelligence.learner_scope import owns_lesson
from nevo.learner_profiles.post_lesson_worker import PostLessonProcessingWorker
from nevo.signal_events.errors import SignalIngestionError
from nevo.signal_events.service import MAX_SIGNAL_BATCH_SIZE, SignalIngestionService

router = APIRouter(prefix="/api/signals", tags=["signals"])

STUDENT_ASK_NEVO_CATEGORIES = {
    "comprehension",
    "vocabulary",
    "navigation",
    "general",
}
TEACHER_ASK_NEVO_CATEGORIES = {
    "student_insight",
    "class_pattern",
    "lesson_recommendation",
    "communication_help",
    "general",
}
FORBIDDEN_ASK_NEVO_TEXT_KEYS = {
    "question",
    "questionText",
    "fullQuestion",
    "prompt",
    "message",
    "text",
}
BREAK_TYPES = {"micro", "movement", "consolidation", "full", "stop_for_day"}
ENGAGEMENT_INDICATORS = {
    "focus_drop",
    "task_switch",
    "navigation_fragmentation",
    "rapid_guessing",
    "steady_progress",
    "return_after_pause",
}


class LessonSessionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: UUID = Field(alias="sessionId")
    lesson_id: UUID | None = Field(default=None, alias="lessonId")
    #: "ask_nevo" added because Ask Nevo had no session to report under, so
    #: its four event types had nowhere to hang and the questions a child asks
    #: outside a lesson were invisible. Ask B15.
    session_type: Literal["lesson", "onboarding", "profiling", "sso", "ask_nevo"] = Field(
        default="lesson", alias="sessionType"
    )
    started_at: datetime = Field(alias="startedAt")
    ended_at: datetime | None = Field(default=None, alias="endedAt")
    completion_status: LessonCompletionStatus = Field(
        default=LessonCompletionStatus.IN_PROGRESS,
        alias="completionStatus",
    )
    exit_position: str | None = Field(
        default=None,
        alias="exitPosition",
        max_length=120,
    )
    break_count: int = Field(default=0, alias="breakCount", ge=0)
    proactive_adjustments_count: int = Field(
        default=0,
        alias="proactiveAdjustmentsCount",
        ge=0,
        description=(
            "Adaptations the child actually saw applied during this session - "
            "simplify, expand, slower, a modality change, a hint. Not offers, "
            "and not decisions the engine made and held back. A Socratic panel "
            "counts when rendered. Initial density spacing does not; a density "
            "change applied mid-session does. Used to review "
            "afterwards how much a session was rearranged; leave it 0 if you "
            "are not counting, which reads as 'not reported' rather than "
            "'none happened'."
        ),
    )


#: Which rewrite of a segment's text was on screen. "standard" is the body
#: as written; the other two are the parse-time rewrites. Design D23 ruled
#: that the engine is told this on every segment, not only where an
#: adaptation changed it - otherwise a child who read the simpler wording all
#: lesson is indistinguishable from one who read the original. Ask B45.
DEPTH_SHOWN_VALUES = ("standard", "simplified", "expanded")


class SignalEventRequest(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    session_id: UUID = Field(alias="sessionId")
    event_type: SignalEventType = Field(alias="eventType")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    event_data: dict[str, Any] = Field(default_factory=dict, alias="eventData")

    @field_validator("event_data")
    @classmethod
    def depth_shown_is_one_of_three(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Refuse a depth nobody can act on. Ask B45.

        Validated rather than accepted loosely, because this one is read back
        as evidence about what a child actually saw: a typo here is a wrong
        answer to "which version did she read", and a wrong answer is worse
        than a missing one.
        """

        shown = value.get("depthShown")
        if shown is not None and shown not in DEPTH_SHOWN_VALUES:
            allowed = ", ".join(DEPTH_SHOWN_VALUES)
            raise ValueError(f"depthShown must be one of: {allowed}.")
        return value

    @field_validator("event_data")
    @classmethod
    def bound_event_data(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 64:
            raise ValueError("Signal event data cannot contain more than 64 keys.")
        validate_signal_privacy(value)
        return value

    @model_validator(mode="after")
    def merge_extra_event_fields(self) -> "SignalEventRequest":
        if self.model_extra:
            self.event_data = {**self.model_extra, **self.event_data}
        self.bound_event_data(self.event_data)
        self._validate_ask_nevo_signal_payload()
        self._validate_modality_outcome()
        self._validate_learning_signal_payload()
        self._settle_break_trigger()
        return self

    def _validate_learning_signal_payload(self) -> None:
        break_events = {
            SignalEventType.BREAK_SUGGESTED,
            SignalEventType.BREAK_TAKEN,
            SignalEventType.BREAK_DECLINED,
            SignalEventType.BREAK_START,
            SignalEventType.BREAK_END,
        }
        if self.event_type in break_events:
            break_type = self.event_data.get("breakType")
            if break_type is not None and break_type not in BREAK_TYPES:
                raise ValueError(
                    "breakType must be micro, movement, consolidation, full, or stop_for_day."
                )
        if (
            self.event_type
            in {
                SignalEventType.SCROLL,
                SignalEventType.TIME_ON_SEGMENT,
            }
            and "depthRatio" in self.event_data
        ):
            ratio = self.event_data.get("depthRatio")
            if not isinstance(ratio, int | float) or not 0 <= float(ratio) <= 1:
                raise ValueError("depthRatio must be a number from 0 to 1.")
        if self.event_type is SignalEventType.TIME_ON_SEGMENT:
            _require_keys(self.event_data, {"segmentId", "durationMs", "depthShown"})
        if self.event_type is SignalEventType.COMPREHENSION_RESPONSE:
            _require_keys(self.event_data, {"questionId"})
            self.event_data.setdefault("source", "checkpoint")
            if self.event_data.get("source") not in {"checkpoint", "assessment"}:
                raise ValueError("comprehension_response source must be checkpoint or assessment.")
            if "correct" in self.event_data:
                raise ValueError("Correctness is marked on the server and must not be sent.")
        if self.event_type is SignalEventType.ENGAGEMENT_SIGNAL:
            _require_keys(self.event_data, {"indicator", "value"})
            if self.event_data.get("indicator") not in ENGAGEMENT_INDICATORS:
                allowed = ", ".join(sorted(ENGAGEMENT_INDICATORS))
                raise ValueError(f"engagement_signal indicator must be one of: {allowed}.")
            value = self.event_data.get("value")
            if not isinstance(value, int | float) or isinstance(value, bool) or value < 0:
                raise ValueError("engagement_signal value must be a non-negative number.")
        if self.event_type is SignalEventType.READING_CHUNK_VIEWED:
            _require_keys(self.event_data, {"segmentId", "chunkId", "action", "formFactor"})
            if self.event_data.get("action") not in {"entered", "passed"}:
                raise ValueError("reading_chunk_viewed action must be entered or passed.")
            if self.event_data.get("formFactor") not in {"phone", "tablet", "desktop"}:
                raise ValueError("formFactor must be phone, tablet, or desktop.")
            duration = self.event_data.get("durationMs")
            if duration is not None and (
                not isinstance(duration, int | float) or isinstance(duration, bool) or duration < 0
            ):
                raise ValueError("durationMs must be a non-negative number.")

    def _validate_modality_outcome(self) -> None:
        if self.event_type is not SignalEventType.MODALITY_SWITCH_OUTCOME:
            return
        _require_keys(self.event_data, {"segmentId"})
        outcome = self.event_data.get("outcome")
        if outcome is None and not {"from", "to", "timeOnSegment"}.issubset(self.event_data):
            _require_keys(
                self.event_data,
                {"modality", "comprehensionScore", "engagementScore", "timeOnSegment"},
            )
        for key in ("from", "to", "modality"):
            value = self.event_data.get(key)
            if value is not None and value not in {"text", "audio", "visual", "interactive"}:
                raise ValueError(f"{key} must be text, audio, visual, or interactive.")
        for key in ("comprehensionScore", "engagementScore"):
            score = self.event_data.get(key)
            if score is not None and (
                not isinstance(score, int | float)
                or isinstance(score, bool)
                or not 0 <= float(score) <= 100
            ):
                raise ValueError(f"{key} must be a number from 0 to 100.")
        elapsed = self.event_data.get("timeOnSegment")
        if elapsed is not None and (
            not isinstance(elapsed, int | float) or isinstance(elapsed, bool) or elapsed < 0
        ):
            raise ValueError("timeOnSegment must be milliseconds as a non-negative number.")
        if outcome is None:
            return
        if outcome not in {"better", "worse", "no_change"}:
            raise ValueError("Modality switch outcome must be better, worse, or no_change.")

    def _validate_ask_nevo_signal_payload(self) -> None:
        if self.event_type not in {
            SignalEventType.ASK_NEVO_QUESTION_STUDENT,
            SignalEventType.ASK_NEVO_QUESTION_TEACHER,
            SignalEventType.ASK_NEVO_CANNOT_HELP,
            SignalEventType.ASK_NEVO_REDIRECT_USED,
        }:
            return
        leaked_keys = FORBIDDEN_ASK_NEVO_TEXT_KEYS.intersection(self.event_data)
        if leaked_keys:
            joined = ", ".join(sorted(leaked_keys))
            raise ValueError(f"Ask Nevo signal cannot include full text fields: {joined}.")
        if self.event_type is SignalEventType.ASK_NEVO_QUESTION_STUDENT:
            _require_keys(
                self.event_data,
                {
                    "studentId",
                    "currentPage",
                    "lessonId",
                    "segmentId",
                    "questionCategory",
                },
            )
            _require_category(
                self.event_data,
                allowed=STUDENT_ASK_NEVO_CATEGORIES,
            )
        elif self.event_type is SignalEventType.ASK_NEVO_QUESTION_TEACHER:
            _require_keys(
                self.event_data,
                {
                    "teacherId",
                    "currentPage",
                    "questionCategory",
                },
            )
            _require_category(
                self.event_data,
                allowed=TEACHER_ASK_NEVO_CATEGORIES,
            )
        elif self.event_type is SignalEventType.ASK_NEVO_CANNOT_HELP:
            _require_keys(self.event_data, {"role", "currentPage"})
            if self.event_data.get("role") not in {"student", "teacher"}:
                raise ValueError("Ask Nevo cannot-help role must be student or teacher.")
        elif self.event_type is SignalEventType.ASK_NEVO_REDIRECT_USED:
            _require_keys(self.event_data, {"role", "currentPage", "redirectTarget"})
            if self.event_data.get("role") not in {"student", "teacher"}:
                raise ValueError("Ask Nevo redirect role must be student or teacher.")

    def _settle_break_trigger(self) -> None:
        """Close the break trigger to the four, folding the old name in."""

        if self.event_type not in {
            SignalEventType.BREAK_SUGGESTED,
            SignalEventType.BREAK_START,
            SignalEventType.BREAK_TAKEN,
            SignalEventType.BREAK_DECLINED,
            SignalEventType.BREAK_END,
        }:
            return
        raw = self.event_data.get("trigger")
        if raw is None:
            return
        trigger = RETIRED_BREAK_TRIGGERS.get(str(raw), str(raw))
        if trigger not in BREAK_TRIGGERS:
            joined = ", ".join(sorted(BREAK_TRIGGERS))
            raise ValueError(f"Break trigger must be one of: {joined}.")
        self.event_data = {**self.event_data, "trigger": trigger}


#: What started a break, closed to the four the client actually sends.
#:
#: Free text until now, which meant the one field saying why a child stopped
#: could not be grouped or counted - and the question of what belonged in it
#: had been open since 17 September.
#:
#: "plan_offer" replaces "affect_offer": the offer stopped being gated on
#: affect, so the old name described a condition that no longer applies.
#: Both are accepted while the client switches over; the old one is folded to
#: the new one on the way in, so nothing downstream has to know there were
#: ever two names for it.
BREAK_TRIGGERS: frozenset[str] = frozenset(
    {
        #: The plan scheduled it after a segment.
        "adaptation_plan",
        #: The child accepted a break the load-time plan offered.
        "plan_offer",
        #: The child accepted one from the mid-lesson /adapt answer.
        "engine_offer",
        #: The child chose "Take a break first" at a module boundary.
        "module_boundary",
        "student_request",
    }
)

#: The old spelling, mapped rather than refused, so the client can switch in
#: its own change and not in lockstep with this deploy.
RETIRED_BREAK_TRIGGERS: dict[str, str] = {"affect_offer": "plan_offer"}


def _require_keys(payload: dict[str, Any], keys: set[str]) -> None:
    missing = sorted(key for key in keys if payload.get(key) in {None, ""})
    if missing:
        joined = ", ".join(missing)
        raise ValueError(f"Ask Nevo signal missing required field(s): {joined}.")


def _require_category(payload: dict[str, Any], *, allowed: set[str]) -> None:
    category = payload.get("questionCategory")
    if category not in allowed:
        joined = ", ".join(sorted(allowed))
        raise ValueError(f"Ask Nevo questionCategory must be one of: {joined}.")


class SignalContractResponse(BaseModel):
    """One signal type, as a client needs to know it."""

    model_config = ConfigDict(populate_by_name=True)

    event_type: SignalEventType = Field(alias="eventType")
    trigger: str
    #: The keys eventData carries. A key in brackets is optional.
    payload: list[str]
    #: True where this type is written on the server. A client sending one
    #: would have it counted twice.
    server_written: bool = Field(default=False, alias="serverWritten")


@router.get("/catalogue", response_model=list[SignalContractResponse])
async def signal_catalogue() -> list[SignalContractResponse]:
    """Every signal type, its trigger and its payload. Ask B37.

    The triggers were written as comments beside the enum, which reaches
    nobody generating a client - openapi.json carried the names and nothing
    else. They are also rendered into the enum's own schema description now,
    but this is the form a test can assert against, so a client and the
    server cannot drift without something failing.
    """

    return [
        SignalContractResponse(
            eventType=event_type,
            trigger=contract.trigger,
            payload=list(contract.payload),
            serverWritten="Server-written" in contract.trigger,
        )
        for event_type, contract in SIGNAL_CONTRACTS.items()
    ]


class SignalBatchRequest(BaseModel):
    session: LessonSessionRequest
    events: list[SignalEventRequest] = Field(
        min_length=1,
        max_length=MAX_SIGNAL_BATCH_SIZE,
    )


class SignalBatchResponse(BaseModel):
    model_config = CAMEL_CONFIG

    session_id: UUID
    accepted_events: int
    #: True when the sitting's lesson has been withdrawn from this child since
    #: it was opened (S52). The events are still kept; the player should
    #: close the lesson and say so. lessonWithdrawnReason is the teacher's
    #: cancellation reason.
    lesson_withdrawn: bool = False
    lesson_withdrawn_reason: str | None = None
    #: The child's line (S72), the same as the 410's message. Null unless
    #: lessonWithdrawn.
    lesson_withdrawn_message: str | None = None

    @classmethod
    def from_receipt(
        cls, receipt: SignalIngestionReceipt, withdrawn: str | None = None
    ) -> "SignalBatchResponse":
        return cls(
            session_id=receipt.session_id,
            accepted_events=receipt.accepted_events,
            lesson_withdrawn=withdrawn is not None,
            lesson_withdrawn_reason=withdrawn,
            lesson_withdrawn_message=(LESSON_WITHDRAWN_MESSAGE if withdrawn is not None else None),
        )


def get_signal_ingestion_service(request: Request) -> SignalIngestionService:
    service = getattr(request.app.state, "signal_ingestion_service", None)
    if not isinstance(service, SignalIngestionService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Signal ingestion is temporarily unavailable.",
            },
        )
    return service


SignalIngestionDependency = Annotated[
    SignalIngestionService,
    Depends(get_signal_ingestion_service),
]


async def _require_confirmed_consent(request: Request, principal: AuthPrincipal) -> None:
    """Stop collection unless the child's processing consent is confirmed.

    Resolved here rather than injected as a route dependency, and that is the
    point rather than a detail. A dependency resolves before the handler, so
    an unreachable consent service answered 503 to a request this route
    should have refused with 403 or 422 on its own terms - the second time a
    route-level gate has turned a client's own mistake into a server fault.

    A missing consent service is not permission to collect evidence. An
    unavailable gate fails closed before the ingestion service is called.
    """

    service = getattr(request.app.state, "consent_service", None)
    if service is None:
        raise HTTPException(
            503,
            detail={
                "code": "consent_service_unavailable",
                "message": "Consent could not be checked. No learning events were accepted.",
            },
        )
    try:
        await service.require_student_consent(principal)
    except ConsentError as error:
        raise public_consent_error(error) from error
    except Exception as error:
        raise HTTPException(
            503,
            detail={
                "code": "consent_service_unavailable",
                "message": "Consent could not be checked. No learning events were accepted.",
            },
        ) from error


async def _require_own_lesson(
    session: AsyncSession, principal: AuthPrincipal, lesson_id: UUID | None
) -> None:
    if lesson_id is None:
        return
    learner = await session.get(User, principal.user_id)
    if learner is None or not owns_lesson(learner, await session.get(Lesson, lesson_id)):
        raise HTTPException(404, detail={"code": "lesson_not_found"})


@router.post(
    "/",
    response_model=SignalBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {
            "description": (
                "consent_pending, consent_required, consent_withdrawn or student_required"
            )
        },
        404: {"description": "lesson_session_not_found, or on /me lesson_not_found"},
        503: {"description": "consent_service_unavailable; no events are accepted"},
    },
)
async def ingest_signal_batch(
    payload: SignalBatchRequest,
    principal: PrincipalDependency,
    service: SignalIngestionDependency,
    request: Request,
    session: DatabaseSession,
) -> SignalBatchResponse:
    """Take a batch of signals for the child who sent them.

    Confirmed processing consent is checked on every batch, independently of
    any browser gate. Pending, not-sent, missing and withdrawn consent refuse
    ingestion; unavailable consent checks fail closed.
    """

    if principal.role != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "student_required", "message": "Student account required."},
        )
    if principal.account_type == AccountType.INDIVIDUAL:
        # /me: no school consent record to ask for (ruling A; see
        # require_learning_consent_if_student). The lesson has to be theirs.
        await _require_own_lesson(session, principal, payload.session.lesson_id)
    else:
        await _require_confirmed_consent(request, principal)
    sitting = await session.get(LessonSession, payload.session.session_id)
    if sitting is not None and sitting.student_id != principal.user_id:
        raise HTTPException(404, detail={"code": "lesson_session_not_found"})

    def adjusted_data(event: SignalEventRequest) -> dict[str, Any]:
        data = dict(event.event_data)
        from nevo.core.config import get_settings

        if not get_settings().focus_timing_verified:
            return data
        duration_key = (
            "durationMs"
            if event.event_type
            in {
                SignalEventType.TIME_ON_SEGMENT,
                SignalEventType.READING_CHUNK_VIEWED,
            }
            else "timeOnSegment"
            if event.event_type is SignalEventType.MODALITY_SWITCH_OUTCOME
            else None
        )
        if (
            duration_key is None
            or not isinstance(data.get(duration_key), int | float)
            or isinstance(data.get(duration_key), bool)
        ):
            return data
        if sitting is None:
            data[duration_key] = 0
            data["awayTimingUnestablished"] = True
            return data
        event_at = datetime.now(UTC)
        if event.timestamp.tzinfo is None or abs((event_at - event.timestamp).total_seconds()) > 30:
            data["awayTimingUnestablished"] = True
            data[duration_key] = 0
            return data
        effective = active_response_ms(
            sitting,
            int(data[duration_key]),
            at=event_at,
            segment_id=str(data.get("segmentId")) if data.get("segmentId") else None,
        )
        if effective is None:
            data["awayTimingUnestablished"] = True
            data[duration_key] = 0
        else:
            data[duration_key] = effective
            data["awayTimeExcluded"] = True
        return data

    try:
        receipt = await service.ingest(
            SignalIngestionBatch(
                session=LessonSessionSnapshot(
                    id=payload.session.session_id,
                    student_id=principal.user_id,
                    lesson_id=payload.session.lesson_id,
                    session_type=payload.session.session_type,
                    started_at=payload.session.started_at,
                    ended_at=payload.session.ended_at,
                    completion_status=payload.session.completion_status,
                    exit_position=payload.session.exit_position,
                    break_count=payload.session.break_count,
                    proactive_adjustments_count=(payload.session.proactive_adjustments_count),
                ),
                events=tuple(
                    SignalEventDraft(
                        student_id=principal.user_id,
                        session_id=event.session_id,
                        event_type=event.event_type,
                        event_data=adjusted_data(event),
                        timestamp=event.timestamp,
                    )
                    for event in payload.events
                ),
            )
        )
    except SignalIngestionError as error:
        raise public_signal_error(error) from error
    if (
        payload.session.lesson_id is not None
        and payload.session.completion_status is LessonCompletionStatus.COMPLETED
    ):
        worker = getattr(request.app.state, "post_lesson_worker", None)
        if isinstance(worker, PostLessonProcessingWorker):
            await worker.enqueue(
                session_id=payload.session.session_id,
                student_id=principal.user_id,
                completed_at=payload.session.ended_at,
            )
    lesson_id = payload.session.lesson_id or (sitting.lesson_id if sitting else None)
    withdrawn = (
        await lesson_withdrawal(session, principal.user_id, lesson_id) if lesson_id else None
    )
    return SignalBatchResponse.from_receipt(receipt, withdrawn)


def public_signal_error(error: SignalIngestionError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": error.code,
            "message": error.public_message,
        },
    )
