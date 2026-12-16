"""Ask Nevo for /me learners: /api/v1/me/ask-nevo.

The school route (/api/v1/ask-nevo) on the same principles - the asker is
who signed in and cannot be anyone else, in-lesson help stays with the
lesson's guided questions, a minor needs a guardian's consent, nothing is
answered without the safety and compliance checks, and conversations are the
asker's alone - with three things a /me learner needs instead:

- the allowance is their plan's (nevo.me.ask): a day's share and a ceiling
  for the plan period, and the refusal says which ran out, when it comes
  back, and which plan gives more;
- every answer says what is left, so the screen updates without a second
  call;
- Nevo reads the learner's own uploads, and the lesson they are asking about
  is read in up front.

Behind ME_ASK_NEVO_ENABLED (off: 404) until Lydia approves its words.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field

from nevo.ai_gateway.errors import AiGatewayError
from nevo.api import me_responses
from nevo.api.ai_gateway import public_ai_error
from nevo.api.ask_nevo import (
    AnswerBlockResponse,
    AskNevoDependency,
    HelpfulnessRequest,
    ThreadSummaryResponse,
    ThreadTranscriptResponse,
)
from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.response_models import CamelResponse
from nevo.ask_nevo.errors import AskNevoDailyLimitError
from nevo.ask_nevo.formatting import AnswerFormat, render_answer, structure_answer
from nevo.consent.guardian import consent_view
from nevo.core.config import get_settings
from nevo.db.models.account import User
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.ask_nevo.entities import AskNevoContextIds, AskNevoRequest
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory, AskNevoRole
from nevo.intelligence.learner_scope import is_individual
from nevo.me.ask import AskPlan, ask_plan
from nevo.me.learners import load_learner, own_lesson


def _switched_on() -> None:
    if not get_settings().me_ask_nevo_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not Found")


#: The switch is checked before anything else the route depends on, so an off
#: route is a plain 404 rather than whatever its first dependency says.
router = APIRouter(prefix="/api/v1/me/ask-nevo", tags=["me"], dependencies=[Depends(_switched_on)])

#: Pages where help comes from the lesson's own guided questions, as on the
#: school route: Ask Nevo answering mid-lesson would do the learner's
#: thinking for them.
IN_LESSON_PAGES = {"lesson_player", "calculation_player", "student_lesson"}


class MeAskRequest(CamelResponse):
    question: str = Field(min_length=2, max_length=2_000)
    #: Where the learner asked from, e.g. "home", "lesson_complete".
    current_page: str = Field(default="home", min_length=2, max_length=120)
    #: The learner's own lesson the question is about, if any. Its outline,
    #: and the part named by segmentId in full, are read in up front.
    lesson_id: UUID | None = None
    segment_id: str | None = Field(default=None, max_length=120)
    #: Send back the threadId of an answer to continue the same chat.
    thread_id: UUID | None = None


class PlanUpgrade(CamelResponse):
    tier: str
    name: str
    price_naira: int | None


class MeAskAllowance(CamelResponse):
    """What is left, in questions, never in tokens."""

    #: The plan the allowance comes from: free, monthly_12 or monthly_25.
    tier: str
    #: What can be asked right now: the smaller of the two below.
    questions_left: int
    questions_left_today: int
    questions_left_this_period: int
    #: True once there is not enough left to answer properly.
    exhausted: bool
    #: Which allowance ran out: "day" (back tomorrow) or "plan" (back when
    #: the plan period renews). Null while there is some left.
    limit: Literal["day", "plan"] | None = None
    #: When asking works again; the day's reset while there is some left.
    resets_at: datetime
    #: When the plan period, and with it the period's questions, renews.
    period_resets_at: datetime | None = None
    #: Ready to render when exhausted. DRAFT copy, for Lydia.
    message: str = ""
    #: When exhausted: "upgrade" (upgradeTo names the plan) or "contact" on
    #: the top plan. Null while there is some left.
    offer: Literal["upgrade", "contact"] | None = None
    upgrade_to: PlanUpgrade | None = None

    @classmethod
    def of(cls, plan: AskPlan) -> MeAskAllowance:
        upgrade = plan.upgrade_to if plan.offer == "upgrade" else None
        return cls(
            tier=plan.tier.key,
            questions_left=plan.questions_left,
            questions_left_today=plan.questions_left_today,
            questions_left_this_period=plan.questions_left_this_period,
            exhausted=plan.exhausted,
            limit=plan.limit,
            resets_at=plan.allowance.available_again_at,
            period_resets_at=plan.allowance.month_resets_at,
            message=plan.message(),
            offer=plan.offer,
            upgrade_to=(
                PlanUpgrade(tier=upgrade.key, name=upgrade.name, price_naira=upgrade.price_naira)
                if upgrade is not None
                else None
            ),
        )


class MeAskResponse(CamelResponse):
    #: Normalised Markdown, as on the school route.
    answer: str
    #: False when Ask Nevo declined; the answer is still safe to render.
    can_help: bool
    cannot_help_reason: str | None = None
    blocks: list[AnswerBlockResponse] = Field(default_factory=list)
    plain_text: str = ""
    answer_format: AnswerFormat = AnswerFormat.PLAIN
    question_category: AskNevoQuestionCategory
    interaction_id: UUID
    #: Send back as threadId to continue this chat.
    thread_id: UUID | None = None
    #: What is left after this answer, so the screen needs no second call.
    allowance: MeAskAllowance


async def _learner(session: DatabaseSession, user_id: UUID) -> User:
    user = await load_learner(session, user_id)
    if user is None or not is_individual(user) or user.role is not UserRole.STUDENT:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not Found")
    return user


def _limit_reached(plan: AskPlan) -> HTTPException:
    allowance = MeAskAllowance.of(plan)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            # ask_nevo_daily_limit is the school route's code, kept so a
            # client that already handles it keeps working; limit says which.
            "code": "ask_nevo_daily_limit" if plan.limit == "day" else "ask_nevo_plan_limit",
            "message": allowance.message,
            "resetsAt": allowance.resets_at.isoformat(),
            "allowance": allowance.model_dump(by_alias=True, mode="json"),
        },
    )


@router.post(
    "",
    response_model=MeAskResponse,
    responses={
        **me_responses.NOT_FOUND,
        403: {
            "description": (
                "ask_consent_required: a minor's guardian has not consented yet "
                "(guardianContact names where the request went); "
                "content_safety_blocked when the question itself is refused."
            )
        },
        409: {"description": "use_lesson_guidance: in-lesson help uses the guided questions."},
        429: {
            "description": (
                "ask_nevo_daily_limit (today's share is used; back tomorrow) or "
                "ask_nevo_plan_limit (the plan period's questions are used). Both "
                "carry message, resetsAt and the full allowance, with offer and "
                "upgradeTo when a bigger plan gives more."
            )
        },
        503: {"description": "safety_check_unavailable: nothing is answered unchecked."},
    },
)
async def ask(
    payload: MeAskRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: AskNevoDependency,
) -> MeAskResponse:
    user = await _learner(session, principal.user_id)
    if payload.current_page in IN_LESSON_PAGES:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "code": "use_lesson_guidance",
                "message": (
                    "Use this lesson's guided questions. Ask Nevo is available "
                    "on Home and after the lesson."
                ),
            },
        )
    view = await consent_view(session, user)
    if view.blocked:
        # The same rule as upload: a minor's questions go to an AI provider,
        # which waits on their guardian, as preparing a lesson does.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ask_consent_required",
                "guardianContact": view.guardian_contact,
                "message": "Ask Nevo opens once your parent or guardian has said yes.",
            },
        )
    if (
        payload.lesson_id is not None
        and await own_lesson(session, user.id, payload.lesson_id) is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail={"code": "lesson_not_found"})
    plan = await ask_plan(session, user)
    if plan.exhausted:
        raise _limit_reached(plan)
    # Nothing of this session is needed while the model writes, which can take
    # several seconds; the service opens its own.
    await session.commit()
    try:
        result = await service.ask(
            actor_user_id=user.id,
            request=AskNevoRequest(
                role=AskNevoRole.STUDENT,
                current_page=payload.current_page,
                context_ids=AskNevoContextIds(
                    lesson_id=payload.lesson_id,
                    segment_id=payload.segment_id,
                    thread_id=payload.thread_id,
                ),
                question=payload.question,
                individual=True,
            ),
            allowance=plan.allowance,
        )
    except AskNevoDailyLimitError as limit:
        raise _limit_reached(plan) from limit
    except AiGatewayError as error:
        raise public_ai_error(error, audience="learner", about="question") from error
    structured = structure_answer(result.answer)
    after = await ask_plan(session, user)
    return MeAskResponse(
        answer=render_answer(result.answer),
        can_help=result.can_help,
        cannot_help_reason=result.cannot_help_reason,
        blocks=[
            AnswerBlockResponse(
                type=block.type, text=block.text, items=list(block.items), level=block.level
            )
            for block in structured.blocks
        ],
        plain_text=structured.plain_text,
        answer_format=structured.format,
        question_category=result.question_category,
        interaction_id=result.interaction_id,
        thread_id=result.thread_id,
        allowance=MeAskAllowance.of(after),
    )


@router.get("/allowance", response_model=MeAskAllowance, responses=me_responses.NOT_FOUND)
async def allowance(principal: PrincipalDependency, session: DatabaseSession) -> MeAskAllowance:
    """What this learner's plan has left to ask, today and this period."""

    user = await _learner(session, principal.user_id)
    return MeAskAllowance.of(await ask_plan(session, user, datetime.now(UTC)))


@router.get(
    "/threads", response_model=list[ThreadSummaryResponse], responses=me_responses.NOT_FOUND
)
async def list_threads(
    principal: PrincipalDependency, session: DatabaseSession, service: AskNevoDependency
) -> list[ThreadSummaryResponse]:
    """This learner's own past conversations, most recent first."""

    user = await _learner(session, principal.user_id)
    return [
        ThreadSummaryResponse.from_summary(item)
        for item in await service.list_threads(actor_user_id=user.id)
    ]


@router.get(
    "/threads/{thread_id}",
    response_model=ThreadTranscriptResponse,
    responses=me_responses.NOT_FOUND,
)
async def read_thread(
    thread_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: AskNevoDependency,
) -> ThreadTranscriptResponse:
    user = await _learner(session, principal.user_id)
    transcript = await service.read_thread(actor_user_id=user.id, thread_id=thread_id)
    if transcript is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail={"code": "thread_not_found", "message": "No such conversation."},
        )
    return ThreadTranscriptResponse.from_transcript(transcript)


@router.delete(
    "/threads/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=me_responses.NOT_FOUND,
)
async def delete_thread(
    thread_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: AskNevoDependency,
) -> None:
    user = await _learner(session, principal.user_id)
    if not await service.delete_thread(actor_user_id=user.id, thread_id=thread_id):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail={"code": "thread_not_found", "message": "No such conversation."},
        )


@router.post(
    "/{interaction_id}/helpfulness",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=me_responses.NOT_FOUND,
)
async def record_helpfulness(
    interaction_id: UUID,
    payload: HelpfulnessRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: AskNevoDependency,
) -> None:
    user = await _learner(session, principal.user_id)
    if not await service.record_helpfulness(
        actor_user_id=user.id, interaction_id=interaction_id, helpful=payload.helpful
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Interaction not found")
