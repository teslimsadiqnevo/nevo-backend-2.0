from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from nevo.ai_gateway.errors import AiGatewayError
from nevo.api.ai_gateway import public_ai_error
from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.consent import StudentLearningConsent
from nevo.api.dependencies import DatabaseSession
from nevo.ask_nevo.errors import AskNevoDailyLimitError
from nevo.ask_nevo.formatting import (
    AnswerBlockType,
    AnswerFormat,
    render_answer,
    structure_answer,
)
from nevo.ask_nevo.service import AskNevoService
from nevo.domain.ask_nevo.entities import (
    AskNevoContextIds,
    AskNevoRequest,
    AskNevoResponse,
    ThreadSummary,
    ThreadTranscript,
)
from nevo.domain.ask_nevo.vocabulary import (
    AskNevoMessageAuthor,
    AskNevoQuestionCategory,
    AskNevoRefusalReason,
    AskNevoRole,
)

router = APIRouter(prefix="/api/v1/ask-nevo", tags=["ask-nevo"])


class ContextIdsRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID | None = Field(default=None, alias="studentId")
    class_id: UUID | None = Field(default=None, alias="classId")
    lesson_id: UUID | None = Field(default=None, alias="lessonId")
    segment_id: str | None = Field(default=None, alias="segmentId", max_length=120)
    thread_id: UUID | None = Field(default=None, alias="threadId")


class AskRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    role: AskNevoRole
    current_page: str = Field(alias="currentPage", min_length=2, max_length=120)
    context_ids: ContextIdsRequest = Field(alias="contextIds")
    question: str = Field(min_length=2, max_length=2_000)


class AnswerBlockResponse(BaseModel):
    """One renderable piece of an answer.

    A client that only handles ``paragraph`` can render ``text`` for every
    block and still be correct, so adopting this is optional.
    """

    model_config = ConfigDict(populate_by_name=True)

    type: AnswerBlockType
    text: str = ""
    items: list[str] = Field(default_factory=list)
    level: int = 0


class AnswerAction(BaseModel):
    """S107: a follow-up a teacher can take from an answer.

    kind is what the app routes on; target is the teacher route, for the
    same check as a notification link. label is the walkthrough's own words.
    """

    model_config = CAMEL_CONFIG

    kind: Literal["open_profile", "recommend_lesson", "open_class"]
    label: str
    target: str


class AskResponse(BaseModel):
    model_config = CAMEL_CONFIG

    #: S107: teacher answers about a child or a class carry these; empty for
    #: a learner, for a declined question, and when there is no context.
    actions: list[AnswerAction] = Field(default_factory=list)

    #: Normalized Markdown. Headings are bold; spacing and list markers are
    #: stable, with malformed emphasis markers removed.
    answer: str
    #: False when Ask Nevo deliberately declined the question. The answer is
    #: still safe to render, and the client can show its handoff action.
    can_help: bool = Field(alias="canHelp")
    cannot_help_reason: str | None = Field(default=None, alias="cannotHelpReason")
    #: The same answer normalised into blocks. Parsed once here rather than in
    #: each client, so every surface renders identically.
    blocks: list[AnswerBlockResponse] = Field(default_factory=list)
    #: The answer flattened back to prose, markers removed. For clients that
    #: want one string and no block handling.
    plain_text: str = Field(default="", alias="plainText")
    #: Whether the model actually produced structure this time.
    answer_format: AnswerFormat = Field(
        default=AnswerFormat.PLAIN,
        alias="answerFormat",
    )
    question_category: AskNevoQuestionCategory
    interaction_id: UUID
    ai_gateway_call_id: UUID
    #: The conversation this answer belongs to. Send it back as
    #: contextIds.threadId on the next question to continue the same chat.
    thread_id: UUID | None = Field(default=None, alias="threadId")

    @classmethod
    def from_result(cls, result: AskNevoResponse) -> "AskResponse":
        structured = structure_answer(result.answer)
        return cls(
            answer=render_answer(result.answer),
            can_help=result.can_help,
            cannot_help_reason=result.cannot_help_reason,
            blocks=[
                AnswerBlockResponse(
                    type=block.type,
                    text=block.text,
                    items=list(block.items),
                    level=block.level,
                )
                for block in structured.blocks
            ],
            plain_text=structured.plain_text,
            answer_format=structured.format,
            question_category=result.question_category,
            interaction_id=result.interaction_id,
            ai_gateway_call_id=result.ai_gateway_call_id,
            thread_id=result.thread_id,
        )


class HelpfulnessRequest(BaseModel):
    helpful: bool


def get_ask_nevo_service(request: Request) -> AskNevoService:
    service = getattr(request.app.state, "ask_nevo_service", None)
    if not isinstance(service, AskNevoService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Ask Nevo is temporarily unavailable.",
            },
        )
    return service


AskNevoDependency = Annotated[AskNevoService, Depends(get_ask_nevo_service)]


#: Which asking roles each signed-in role may use. An administrator may ask as
#: a teacher too, because a SENCO reading one class is doing a teacher's job.
_ROLES_FOR_PRINCIPAL: dict[str, tuple[AskNevoRole, ...]] = {
    "student": (AskNevoRole.STUDENT,),
    "teacher": (AskNevoRole.TEACHER,),
    "parent_guardian": (AskNevoRole.PARENT,),
    "senco_admin": (AskNevoRole.ADMIN, AskNevoRole.TEACHER),
    "other_admin": (AskNevoRole.ADMIN, AskNevoRole.TEACHER),
}


@router.post(
    "/",
    response_model=AskResponse,
    responses={
        409: {"description": "use_lesson_guidance: in-lesson help uses the Socratic panel."},
        403: {
            "description": (
                "content_safety_blocked, ask_role_forbidden, student_context_forbidden, "
                "consent_pending, consent_required, or consent_withdrawn when learner "
                "processing has been suspended. A role or context refusal also carries "
                "reason, one of role_not_available_to_account, account_cannot_ask or "
                "another_learners_context, and availableRoles for the role refusals."
            ),
        },
        429: {
            "description": (
                "ask_nevo_daily_limit when the day's allowance is spent. The "
                "body carries a message written for the reader and resetsAt, "
                "so the screen can say when rather than only no."
            ),
        },
        503: {
            "description": (
                "safety_check_unavailable or consent_service_unavailable: "
                "no answer is delivered without completed checks."
            )
        },
    },
)
async def ask_nevo(
    payload: AskRequest,
    principal: PrincipalDependency,
    service: AskNevoDependency,
    session: DatabaseSession,
    consent: StudentLearningConsent = None,
) -> AskResponse:
    del consent
    # The asking role decides both the voice and the tools, so it cannot be
    # whatever the client sends. A learner claiming to be a teacher would
    # otherwise be offered the roster.
    available = _ROLES_FOR_PRINCIPAL.get(principal.role, ())
    if payload.role not in available:
        # The code stays as it was, because clients switch on it today. The
        # reason is the addition: a screen can offer the roles this account
        # does have instead of only saying no. T8, 20 November.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ask_role_forbidden",
                "reason": (
                    AskNevoRefusalReason.ROLE_NOT_AVAILABLE_TO_ACCOUNT.value
                    if available
                    else AskNevoRefusalReason.ACCOUNT_CANNOT_ASK.value
                ),
                "availableRoles": [role.value for role in available],
                "message": "You cannot ask Nevo in that role.",
            },
        )
    if payload.role is AskNevoRole.STUDENT:
        context_student_id = payload.context_ids.student_id or principal.user_id
        if context_student_id != principal.user_id:
            raise HTTPException(
                403,
                detail={
                    "code": "student_context_forbidden",
                    # Nothing is wrong with the role here; the context is. A
                    # screen that cannot tell these apart offers a role
                    # switch for a problem a role switch does not fix.
                    "reason": AskNevoRefusalReason.ANOTHER_LEARNERS_CONTEXT.value,
                    "message": "Student Ask Nevo must use the current student.",
                },
            )
        if payload.current_page in {"lesson_player", "calculation_player", "student_lesson"}:
            raise HTTPException(
                409,
                detail={
                    "code": "use_lesson_guidance",
                    "message": (
                        "Use this lesson's guided questions. Ask Nevo is available "
                        "on Home and after the lesson."
                    ),
                },
            )
    try:
        result = await service.ask(
            actor_user_id=principal.user_id,
            request=AskNevoRequest(
                role=payload.role,
                current_page=payload.current_page,
                context_ids=AskNevoContextIds(
                    student_id=payload.context_ids.student_id,
                    class_id=payload.context_ids.class_id,
                    lesson_id=payload.context_ids.lesson_id,
                    segment_id=payload.context_ids.segment_id,
                    thread_id=payload.context_ids.thread_id,
                ),
                question=payload.question,
            ),
        )
    except AskNevoDailyLimitError as limit:
        # 429, not 403: nothing is forbidden, the day is simply used up. The
        # message is written for the person reading it and can be rendered
        # as it stands.
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": limit.code,
                "message": limit.public_message,
                "resetsAt": limit.allowance.resets_at.isoformat(),
            },
        ) from limit
    except AiGatewayError as error:
        raise public_ai_error(
            error,
            audience="teacher" if payload.role is AskNevoRole.TEACHER else "learner",
            # A question, not lesson content. Lydia's note, 10 November: names
            # stay blocked here, and the reason a teacher reads should say so.
            about="question",
        ) from error
    response = AskResponse.from_result(result)
    if payload.role is AskNevoRole.TEACHER and result.can_help:
        response.actions = await _answer_actions(
            session, payload.context_ids.student_id, payload.context_ids.class_id
        )
    return response


async def _answer_actions(
    session: DatabaseSession, student_id: UUID | None, class_id: UUID | None
) -> list[AnswerAction]:
    from nevo.db.models.account import Class, User

    actions: list[AnswerAction] = []
    if student_id is not None and (student := await session.get(User, student_id)):
        name = student.first_name or "this child"
        actions += [
            AnswerAction(
                kind="open_profile",
                label=f"Open {name}'s profile",
                target=f"/teacher/students/{student_id}",
            ),
            AnswerAction(
                kind="recommend_lesson",
                label="Recommend a lesson",
                target=f"/teacher/students/{student_id}?recommend=1",
            ),
        ]
    elif class_id is not None and (row := await session.get(Class, class_id)):
        actions.append(
            AnswerAction(
                kind="open_class", label=f"Open {row.name}", target=f"/teacher/classes/{class_id}"
            )
        )
    return actions


class AskNevoAllowanceResponse(BaseModel):
    """What is left of the asker's day.

    Questions rather than tokens, because a number of tokens means nothing to
    a child and very little to a teacher. Approximate, and says so.
    """

    model_config = ConfigDict(populate_by_name=True)

    questions_left: int = Field(alias="questionsLeft")
    #: True once there is not enough left to answer properly. The client can
    #: put Ask Nevo away for the day rather than offering a box that refuses.
    exhausted: bool
    resets_at: datetime = Field(alias="resetsAt")
    #: Ready to render when exhausted is true.
    message: str


@router.get("/allowance", response_model=AskNevoAllowanceResponse)
async def read_allowance(
    principal: PrincipalDependency,
    service: AskNevoDependency,
    role: AskNevoRole | None = None,
) -> AskNevoAllowanceResponse:
    """How much asking this person has left today."""

    available = _ROLES_FOR_PRINCIPAL.get(principal.role, ())
    asking_as = role or next(iter(available), None)
    if asking_as is None or asking_as not in available:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ask_role_forbidden",
                "reason": (
                    AskNevoRefusalReason.ROLE_NOT_AVAILABLE_TO_ACCOUNT.value
                    if available
                    else AskNevoRefusalReason.ACCOUNT_CANNOT_ASK.value
                ),
                "availableRoles": [item.value for item in available],
                "message": "You cannot ask Nevo in that role.",
            },
        )
    allowance = await service.allowance(actor_user_id=principal.user_id, role=asking_as)
    return AskNevoAllowanceResponse(
        questionsLeft=allowance.questions_left,
        exhausted=allowance.exhausted,
        resetsAt=allowance.resets_at,
        message=allowance.message(),
    )


class ThreadSummaryResponse(BaseModel):
    """One past conversation, as a list of them shows it."""

    model_config = ConfigDict(populate_by_name=True)

    thread_id: UUID = Field(alias="threadId")
    title: str
    role: AskNevoRole
    message_count: int = Field(alias="messageCount")
    last_message_at: datetime = Field(alias="lastMessageAt")
    created_at: datetime = Field(alias="createdAt")

    @classmethod
    def from_summary(cls, summary: ThreadSummary) -> "ThreadSummaryResponse":
        return cls(
            threadId=summary.thread_id,
            title=summary.title,
            role=summary.role,
            messageCount=summary.message_count,
            lastMessageAt=summary.last_message_at,
            createdAt=summary.created_at,
        )


class ThreadMessageResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    message_id: UUID = Field(alias="messageId")
    author: AskNevoMessageAuthor
    sequence: int
    text: str
    #: The blocks as they were rendered at the time, so reopening a chat shows
    #: what was shown.
    blocks: list[AnswerBlockResponse]
    created_at: datetime = Field(alias="createdAt")


class ThreadTranscriptResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    thread_id: UUID = Field(alias="threadId")
    title: str
    role: AskNevoRole
    created_at: datetime = Field(alias="createdAt")
    messages: list[ThreadMessageResponse]

    @classmethod
    def from_transcript(cls, transcript: ThreadTranscript) -> "ThreadTranscriptResponse":
        return cls(
            threadId=transcript.thread_id,
            title=transcript.title,
            role=transcript.role,
            createdAt=transcript.created_at,
            messages=[
                ThreadMessageResponse(
                    messageId=item.message_id,
                    author=item.author,
                    sequence=item.sequence,
                    text=item.body,
                    blocks=[
                        AnswerBlockResponse(
                            type=AnswerBlockType(block.get("type") or "paragraph"),
                            text=str(block.get("text") or ""),
                            items=[str(entry) for entry in (block.get("items") or [])],
                        )
                        for block in item.blocks
                    ],
                    createdAt=item.created_at,
                )
                for item in transcript.messages
            ],
        )


@router.get("/threads", response_model=list[ThreadSummaryResponse])
async def list_threads(
    principal: PrincipalDependency,
    service: AskNevoDependency,
) -> list[ThreadSummaryResponse]:
    """This asker's own past conversations, most recent first."""
    return [
        ThreadSummaryResponse.from_summary(item)
        for item in await service.list_threads(actor_user_id=principal.user_id)
    ]


@router.get(
    "/threads/{thread_id}",
    response_model=ThreadTranscriptResponse,
    responses={404: {"description": "No such conversation for this user"}},
)
async def read_thread(
    thread_id: UUID,
    principal: PrincipalDependency,
    service: AskNevoDependency,
) -> ThreadTranscriptResponse:
    """One conversation, in order, ready to render.

    Scoped to the person who had it. A learner's questions are not a
    staffroom read, so a teacher resolving this gets a 404 like anyone else.
    """
    transcript = await service.read_thread(
        actor_user_id=principal.user_id,
        thread_id=thread_id,
    )
    if transcript is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "thread_not_found", "message": "No such conversation."},
        )
    return ThreadTranscriptResponse.from_transcript(transcript)


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(
    thread_id: UUID,
    principal: PrincipalDependency,
    service: AskNevoDependency,
) -> None:
    """Let someone throw away a conversation they had."""
    if not await service.delete_thread(
        actor_user_id=principal.user_id,
        thread_id=thread_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "thread_not_found", "message": "No such conversation."},
        )


@router.post(
    "/{interaction_id}/helpfulness",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        403: {"description": "Student: consent_pending, consent_required or consent_withdrawn"},
        503: {"description": "consent_service_unavailable"},
    },
)
async def record_helpfulness(
    interaction_id: UUID,
    payload: HelpfulnessRequest,
    principal: PrincipalDependency,
    service: AskNevoDependency,
    consent: StudentLearningConsent = None,
) -> None:
    found = await service.record_helpfulness(
        actor_user_id=principal.user_id,
        interaction_id=interaction_id,
        helpful=payload.helpful,
    )
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interaction not found")
