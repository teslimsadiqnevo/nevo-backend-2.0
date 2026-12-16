"""/me Ask Nevo: the school's Ask Nevo, for a learner with a plan and no teacher.

Done when: a /me learner can ask about their own lessons in a /me voice, the
answer says what is left, the plan sets the day's and the period's limit and
the refusal says which ran out and what gives more, and the school route's
principles hold - in-lesson help stays with the lesson, a minor waits on a
guardian, and another learner's lesson is never read.
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL, _address, _register

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

ASK = "/api/v1/me/ask-nevo"


@dataclass
class _Result:
    text: str
    input_tokens: int
    output_tokens: int
    call_id: UUID | None = None


class FakeGateway:
    """Answers like the model would, and uses the tools it was offered."""

    def __init__(self) -> None:
        self.requests = []
        self.tool_results: dict[str, dict] = {}

    async def generate(self, request):
        self.requests.append(request)
        if request.tool_executor is not None:
            mine = await request.tool_executor("list_my_own_lessons", {})
            self.tool_results["list_my_own_lessons"] = mine
            for lesson in mine.get("lessons", [])[:1]:
                self.tool_results["get_lesson_content"] = await request.tool_executor(
                    "get_lesson_content", {"lesson_id": lesson["lesson_id"]}
                )
            self.tool_results["get_my_work"] = await request.tool_executor("get_my_work", {})
        return _Result(
            text="**Osmosis**\n\nWater moves to where there is less of it.",
            input_tokens=1_000,
            output_tokens=300,
        )


@pytest.fixture
def asking(me, monkeypatch):
    client, mailer, sessions = me
    from nevo.ai_gateway.compliance import ZeroTagCompliancePolicy
    from nevo.api.me_ask_nevo import router
    from nevo.ask_nevo.repositories import SqlAlchemyAskNevoRepository
    from nevo.ask_nevo.service import AskNevoService
    from nevo.core.config import get_settings

    monkeypatch.setenv("ME_ASK_NEVO_ENABLED", "true")
    get_settings.cache_clear()
    client.app.include_router(router)
    gateway = FakeGateway()
    client.app.state.ask_nevo_service = AskNevoService(
        repository=SqlAlchemyAskNevoRepository(sessions),
        gateway=gateway,
        compliance=ZeroTagCompliancePolicy(),
    )
    return client, mailer, sessions, gateway


def _signed_in(client, mailer, *, born=date(2001, 5, 1)):
    email = _address()
    _register(client, email, born=born)
    token = client.post(
        "/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)}
    ).json()["accessToken"]
    return email, {"Authorization": f"Bearer {token}"}


def _own_lesson(sessions, email, *, held=False):
    from nevo.db.models.account import User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
    from nevo.domain.intelligence.vocabulary import ContentModality, LessonContentType

    async def run():
        async with sessions.begin() as session:
            learner = await session.scalar(select(User).where(User.email == email))
            lesson = Lesson(
                created_by_user_id=learner.id,
                title="Osmosis",
                subject="Biology",
                source_type="pdf",
                status="completed",
            )
            session.add(lesson)
            await session.flush()
            run = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=learner.id, source_type="pdf"
            )
            session.add(run)
            await session.flush()
            for order, (key, body, reasons) in enumerate(
                [
                    ("water", "Water moves across a membrane.", []),
                    ("held", "A part the safety check held.", ["safety_hold"] if held else []),
                ],
                start=1,
            ):
                session.add(
                    LessonSegment(
                        lesson_id=lesson.id,
                        parse_run_id=run.id,
                        segment_key=key,
                        sequence_order=order,
                        content_type=LessonContentType.EXPLANATORY_TEXT,
                        title=key.title(),
                        body=body,
                        available_modalities=[ContentModality.TEXT],
                        review_reasons=reasons,
                    )
                )
            return learner.id, lesson.id

    return asyncio.run(run())


def _spend(sessions, learner_id, units, *, day=None):
    from nevo.ask_nevo.allowance import school_day
    from nevo.db.models.ask_nevo import AskNevoDailyUsage
    from nevo.domain.ask_nevo.vocabulary import AskNevoRole

    async def run():
        async with sessions.begin() as session:
            session.add(
                AskNevoDailyUsage(
                    actor_user_id=learner_id,
                    usage_date=day or school_day(datetime.now(UTC)),
                    role=AskNevoRole.STUDENT,
                    units_spent=units,
                    exchanges=1,
                )
            )

    asyncio.run(run())


def test_switched_off_it_is_not_there(me):
    client, mailer, _ = me
    from nevo.api.me_ask_nevo import router

    client.app.include_router(router)
    _, auth = _signed_in(client, mailer)
    assert client.post(ASK, headers=auth, json={"question": "What is osmosis?"}).status_code == 404
    assert client.get(f"{ASK}/allowance", headers=auth).status_code == 404


def test_a_learner_asks_about_their_own_lesson_in_the_me_voice(asking):
    client, mailer, sessions, gateway = asking
    email, auth = _signed_in(client, mailer)
    _, lesson_id = _own_lesson(sessions, email, held=True)

    before = client.get(f"{ASK}/allowance", headers=auth).json()
    response = client.post(
        ASK,
        headers=auth,
        json={
            "question": "Can you explain this part again?",
            "currentPage": "lesson_complete",
            "lessonId": str(lesson_id),
            "segmentId": "water",
        },
    )

    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["canHelp"] is True
    assert body["threadId"]
    request = gateway.requests[0]
    assert request.prompt_name == "ask_nevo.individual"
    assert "never tell them to ask a teacher" in request.system_instruction_suffix
    offered = {tool["name"] for tool in request.tools}
    assert "list_my_own_lessons" in offered and "get_my_work" not in offered
    # The lesson they asked from is read in up front, held parts left out.
    context = request.variables["context"]
    assert "Water moves across a membrane." in context
    assert "A part the safety check held." not in context
    # The tools read the learner's own uploads, which the school rule refused.
    assert gateway.tool_results["list_my_own_lessons"]["lessons"][0]["title"] == "Osmosis"
    segments = gateway.tool_results["get_lesson_content"]["segments"]
    assert [item["segment_id"] for item in segments] == ["water"]
    assert gateway.tool_results["get_my_work"]["error"] == "not_permitted"
    # The answer says what is left, and it is less than before.
    assert body["allowance"]["tier"] == "free"
    assert body["allowance"]["questionsLeftThisPeriod"] < before["questionsLeftThisPeriod"]
    assert body["allowance"]["exhausted"] is False


def test_the_day_runs_out_before_the_plan(asking):
    client, mailer, sessions, gateway = asking
    email, auth = _signed_in(client, mailer)
    learner_id, _ = _own_lesson(sessions, email)
    from nevo.me.tiers import FREE

    _spend(sessions, learner_id, FREE.ask_units_per_day)

    refused = client.post(ASK, headers=auth, json={"question": "What is osmosis?"})

    assert refused.status_code == 429
    detail = refused.json()["detail"]
    assert detail["code"] == "ask_nevo_daily_limit"
    assert detail["allowance"]["limit"] == "day"
    assert detail["allowance"]["offer"] == "upgrade"
    assert detail["allowance"]["upgradeTo"]["tier"] == "monthly_12"
    assert "today" in detail["message"]
    assert gateway.requests == []


def test_the_plan_period_has_a_ceiling_and_names_the_plan_that_gives_more(asking):
    client, mailer, sessions, _gateway = asking
    email, auth = _signed_in(client, mailer)
    learner_id, _ = _own_lesson(sessions, email)
    from nevo.ask_nevo.allowance import school_day
    from nevo.me.tiers import FREE
    from nevo.me.usage import month_window

    # Spent on an earlier day this month: today is untouched, the month is not.
    start, _ = month_window(datetime.now(UTC))
    first = school_day(start)
    today = school_day(datetime.now(UTC))
    if first == today:
        pytest.skip("The first of the month has no earlier day to spend on.")
    _spend(sessions, learner_id, FREE.ask_units_per_month, day=first)

    allowance = client.get(f"{ASK}/allowance", headers=auth).json()
    refused = client.post(ASK, headers=auth, json={"question": "What is osmosis?"})

    assert allowance["questionsLeftToday"] > 0
    assert allowance["exhausted"] is True and allowance["limit"] == "plan"
    assert refused.status_code == 429
    assert refused.json()["detail"]["code"] == "ask_nevo_plan_limit"
    assert refused.json()["detail"]["allowance"]["upgradeTo"]["name"] == "Standard"


def test_the_school_routes_principles_hold(asking):
    client, mailer, sessions, gateway = asking
    _email, auth = _signed_in(client, mailer)
    other_email, _ = _signed_in(client, mailer)
    _, someone_elses = _own_lesson(sessions, other_email)

    in_lesson = client.post(
        ASK, headers=auth, json={"question": "What is this?", "currentPage": "lesson_player"}
    )
    not_theirs = client.post(
        ASK, headers=auth, json={"question": "What is this?", "lessonId": str(someone_elses)}
    )

    assert in_lesson.status_code == 409
    assert in_lesson.json()["detail"]["code"] == "use_lesson_guidance"
    assert not_theirs.status_code == 404
    assert gateway.requests == []


def test_a_minor_waits_for_their_guardian(asking):
    client, mailer, _, gateway = asking
    _, auth = _signed_in(client, mailer, born=date(datetime.now(UTC).year - 14, 1, 1))

    refused = client.post(ASK, headers=auth, json={"question": "What is osmosis?"})

    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "ask_consent_required"
    assert gateway.requests == []


def test_conversations_are_the_learners_own(asking):
    client, mailer, sessions, _gateway = asking
    email, auth = _signed_in(client, mailer)
    _, other = _signed_in(client, mailer)
    learner_id, _ = _own_lesson(sessions, email)
    from uuid import uuid4

    from nevo.ask_nevo.repositories import SqlAlchemyAskNevoRepository
    from nevo.domain.ask_nevo.vocabulary import AskNevoRole

    # The answer route writes the thread behind its response, which a test
    # client does not wait for; written here the way that write does it.
    thread_id = uuid4()
    asyncio.run(
        SqlAlchemyAskNevoRepository(sessions).append_exchange(
            thread_id=thread_id,
            actor_user_id=learner_id,
            role=AskNevoRole.STUDENT,
            question="What is osmosis?",
            answer="Water moves to where there is less of it.",
            blocks=[],
            interaction_id=None,
        )
    )

    listed = client.get(f"{ASK}/threads", headers=auth).json()
    assert [item["threadId"] for item in listed] == [str(thread_id)]
    assert client.get(f"{ASK}/threads/{thread_id}", headers=auth).status_code == 200
    assert client.get(f"{ASK}/threads/{thread_id}", headers=other).status_code == 404
    assert client.get(f"{ASK}/threads", headers=other).json() == []
    assert client.delete(f"{ASK}/threads/{thread_id}", headers=other).status_code == 404
    assert client.delete(f"{ASK}/threads/{thread_id}", headers=auth).status_code == 204
