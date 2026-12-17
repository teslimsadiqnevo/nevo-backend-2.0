from types import SimpleNamespace
from uuid import UUID

import pytest

from nevo.ai_gateway.compliance import ZeroTagCompliancePolicy
from nevo.ai_gateway.fallback import RuleBasedFallbackGenerator
from nevo.ask_nevo.allowance import Allowance, next_reset, school_day
from nevo.ask_nevo.service import AskNevoService
from nevo.domain.ai_gateway.entities import AiGenerationRequest
from nevo.domain.ai_gateway.vocabulary import AiService
from nevo.domain.ask_nevo.entities import (
    AskNevoContext,
    AskNevoContextIds,
    AskNevoRequest,
)
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory, AskNevoRole

ACTOR_ID = UUID("00000000-0000-4000-8000-000000000001")
CALL_ID = UUID("00000000-0000-4000-8000-000000000002")
RETRY_CALL_ID = UUID("00000000-0000-4000-8000-000000000003")
INTERACTION_ID = UUID("00000000-0000-4000-8000-000000000004")


class FakeGateway:
    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        text = self.texts.pop(0)
        call_id = RETRY_CALL_ID if len(self.requests) > 1 else CALL_ID
        return SimpleNamespace(
            text=text,
            call_id=call_id,
            input_tokens=1_700,
            output_tokens=300,
        )


class FakeRepository:
    async def build_toolset(self, *, actor_user_id, role):
        """No tools in service tests: they cover prompt choice and compliance."""
        return (), None, None

    def __init__(self, spent_units: int = 0) -> None:
        self.logged_question_text = None
        self.category = None
        self.helpful = None
        self.spent_units = spent_units
        self.charges: list[int] = []

    async def allowance(self, *, actor_user_id, role, now):
        return Allowance(
            role=role,
            day=school_day(now),
            spent_units=self.spent_units,
            exchanges=0,
            resets_at=next_reset(now),
        )

    async def charge_allowance(self, *, actor_user_id, role, units, now):
        self.charges.append(units)
        self.spent_units += units

    async def build_context(self, *, actor_user_id, request):
        assert actor_user_id == ACTOR_ID
        return AskNevoContext(
            payload={"current_page": request.current_page, "specific": True},
            student_id_for_gateway=request.context_ids.student_id,
        )

    async def log_interaction(
        self,
        *,
        actor_user_id,
        request,
        category,
        ai_gateway_call_id,
    ):
        assert actor_user_id == ACTOR_ID
        assert ai_gateway_call_id in {CALL_ID, RETRY_CALL_ID}
        self.logged_question_text = None
        self.category = category
        return INTERACTION_ID

    async def record_helpfulness(self, *, actor_user_id, interaction_id, helpful):
        assert interaction_id == INTERACTION_ID
        self.helpful = helpful
        return True


@pytest.mark.asyncio
async def test_ask_nevo_uses_teacher_prompt_and_logs_category() -> None:
    repository = FakeRepository()
    gateway = FakeGateway("Try a shorter worked example first.")
    service = AskNevoService(
        repository=repository,
        gateway=gateway,  # type: ignore[arg-type]
        compliance=ZeroTagCompliancePolicy(),
    )

    result = await service.ask(
        actor_user_id=ACTOR_ID,
        request=AskNevoRequest(
            role=AskNevoRole.TEACHER,
            current_page="student_profile",
            context_ids=AskNevoContextIds(),
            question="What does Amara's pattern tell me?",
        ),
    )

    assert gateway.requests[0].prompt_name == "ask_nevo.teacher"
    assert result.question_category is AskNevoQuestionCategory.PROFILE_PATTERN
    assert result.interaction_id == INTERACTION_ID
    assert repository.logged_question_text is None


@pytest.mark.asyncio
async def test_ask_nevo_retries_zero_tag_violation() -> None:
    service = AskNevoService(
        repository=FakeRepository(),
        gateway=FakeGateway(
            "This looks like a diagnostic issue.",
            "Use a clearer worked example and a quick check-in.",
        ),  # type: ignore[arg-type]
        compliance=ZeroTagCompliancePolicy(),
    )

    result = await service.ask(
        actor_user_id=ACTOR_ID,
        request=AskNevoRequest(
            role=AskNevoRole.STUDENT,
            current_page="lesson_player",
            context_ids=AskNevoContextIds(),
            question="Can you help me understand this?",
        ),
    )

    assert result.answer == "Use a clearer worked example and a quick check-in."
    assert result.ai_gateway_call_id == RETRY_CALL_ID


def test_ask_nevo_fallback_does_not_return_rendered_prompt() -> None:
    fallback = RuleBasedFallbackGenerator(ZeroTagCompliancePolicy())

    response = fallback.generate(
        AiGenerationRequest(
            requester_user_id=ACTOR_ID,
            service=AiService.NARRATIVE,
            prompt_name="ask_nevo.teacher",
            variables={"question": "What needs my attention today?"},
        ),
        user_content=(
            "Teacher question:\nWhat needs my attention today?\n\n"
            'Dynamic teacher context JSON:\n{"actor":{"id":"0000"}}'
        ),
    )

    assert "Teacher question" not in response.text
    assert "Dynamic teacher context JSON" not in response.text
    assert "0000" not in response.text


class LessonPageRepository(FakeRepository):
    async def build_context(self, *, actor_user_id, request):
        return AskNevoContext(
            payload={"current_page": request.current_page},
            student_id_for_gateway=None,
            lesson_id=LESSON_ID,
            lesson_subject="Mathematics",
        )


LESSON_ID = UUID("00000000-0000-4000-8000-000000000005")


@pytest.mark.asyncio
async def test_a_question_on_a_lesson_names_the_lesson_on_its_calls() -> None:
    # Lydia, 2 Dec: tag refusals with their lesson. The repository has found
    # the lesson in the asker's school; every call it makes carries it.
    gateway = FakeGateway("Try a shorter worked example first.")
    service = AskNevoService(
        repository=LessonPageRepository(),
        gateway=gateway,  # type: ignore[arg-type]
        compliance=ZeroTagCompliancePolicy(),
    )

    await service.ask(
        actor_user_id=ACTOR_ID,
        request=AskNevoRequest(
            role=AskNevoRole.TEACHER,
            current_page="lesson",
            context_ids=AskNevoContextIds(lesson_id=LESSON_ID),
            question="How do I explain halves?",
        ),
    )

    tag = gateway.requests[0].lesson_safety_context
    assert (tag.lesson_id, tag.subject) == (str(LESSON_ID), "Mathematics")


@pytest.mark.asyncio
async def test_a_question_off_a_lesson_names_none() -> None:
    gateway = FakeGateway("Try a shorter worked example first.")
    service = AskNevoService(
        repository=FakeRepository(),
        gateway=gateway,  # type: ignore[arg-type]
        compliance=ZeroTagCompliancePolicy(),
    )

    await service.ask(
        actor_user_id=ACTOR_ID,
        request=AskNevoRequest(
            role=AskNevoRole.TEACHER,
            current_page="student_profile",
            context_ids=AskNevoContextIds(),
            question="What does Amara's pattern tell me?",
        ),
    )

    assert gateway.requests[0].lesson_safety_context is None


class FollowUpRepository(FakeRepository):
    """A chat that already has one exchange in it."""

    async def recent_turns(self, *, thread_id, actor_user_id, limit=8):
        return [("asker", "What is this lesson about?"), ("nevo", "It is about osmosis.")]

    async def append_exchange(self, **kwargs):
        return None


def _follow_up(*, individual: bool) -> AskNevoRequest:
    return AskNevoRequest(
        role=AskNevoRole.STUDENT,
        current_page="home",
        context_ids=AskNevoContextIds(thread_id=CALL_ID),
        question="Explain that more simply.",
        individual=individual,
    )


@pytest.mark.asyncio
async def test_a_me_follow_up_is_told_it_is_about_the_last_answer() -> None:
    from nevo.ask_nevo.service import FOLLOW_UP_NOTE

    for individual in (True, False):
        gateway = FakeGateway("Water moves to where there is less water.")
        service = AskNevoService(
            repository=FollowUpRepository(),
            gateway=gateway,  # type: ignore[arg-type]
            compliance=ZeroTagCompliancePolicy(),
        )
        await service.ask(actor_user_id=ACTOR_ID, request=_follow_up(individual=individual))
        sent = gateway.requests[0].variables["question"]
        # /me only: a school's chat is unchanged.
        assert sent.endswith(FOLLOW_UP_NOTE) is individual
        assert sent.startswith("Explain that more simply.")
