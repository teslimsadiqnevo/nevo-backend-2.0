"""Real-world application sets are written for every concept as a lesson is prepared.

11 Dec. They used to exist only when a teacher pressed Generate, so a /me
learner never had one. A set written here reaches a /me learner as an
approved check; a failure is skipped, never the lesson's; nothing is
written twice.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL, me  # noqa: F401
from tests.integration.test_me_lesson_player import _seed_lesson, _signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _row(kind, context, prompt):
    return {
        "kind": kind,
        "context": context,
        "prompt": prompt,
        "options": [
            {"value": "a", "label": "Water moves in"},
            {"value": "b", "label": "Salt moves in"},
            {"value": "c", "label": "Nothing moves"},
        ],
        "answerKey": "a",
        "explanation": "Water crosses the membrane towards the saltier side.",
    }


SET = {
    "items": [
        _row("application_a", "Soaking raisins in water overnight", "Why do raisins swell?"),
        _row("application_b", "Salting slugs in a vegetable garden", "Why do slugs shrivel?"),
        _row("comparison", "A fresh and a salted cucumber slice", "Which slice goes limp?"),
        _row("judgement", "A student says salt is pulled into cells", "Is the student right?"),
    ]
}


SET_TEXT = json.dumps(SET)


class Gateway:
    def __init__(self, text=SET_TEXT, fail=False):
        self.text, self.fail, self.calls = text, fail, 0

    async def generate(self, request):
        self.calls += 1
        if self.fail:
            raise RuntimeError("model unavailable")
        return SimpleNamespace(text=self.text, fallback_used=False, stop_reason="end_turn")


def _run(sessions, gateway, lesson_id, email):
    from nevo.content_parsing.transfer_sets import add_transfer_sets
    from nevo.db.models.account import User

    async def go():
        async with sessions() as session:
            actor = await session.scalar(select(User).where(User.email == email))
        return await add_transfer_sets(sessions, gateway, lesson_id, actor.id)

    return asyncio.run(go())


def _assessment_and_approved(sessions, lesson_id):
    from nevo.api.lesson_review import approved_check_ids, approved_level_ids
    from nevo.db.models.content import Lesson

    async def go():
        async with sessions() as session:
            lesson = await session.get(Lesson, lesson_id)
            return (
                list(lesson.assessment or []),
                await approved_check_ids(session, lesson_id),
                await approved_level_ids(session, lesson_id),
            )

    return asyncio.run(go())


def test_a_me_lesson_gets_a_set_its_learner_can_answer(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    assert _run(sessions, Gateway(), lesson_id, email) == 1
    assessment, approved, levels = _assessment_and_approved(sessions, lesson_id)

    kinds = sorted(item["transferKind"] for item in assessment if item.get("transferKind"))
    assert kinds == ["application_a", "application_b", "comparison", "judgement"]
    for item in assessment:
        assert (str(lesson_id), item["id"]) in approved, "delivered on /me"
        assert (str(lesson_id), item["id"]) in levels, "counts towards its level"
    assert {item["masteryLevel"] for item in assessment} == {"application", "analysis"}


def test_a_set_is_never_written_twice(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    assert _run(sessions, Gateway(), lesson_id, email) == 1
    again = Gateway()
    assert _run(sessions, again, lesson_id, email) == 0
    assert again.calls == 0, "no model call for a concept that has its set"


@pytest.mark.parametrize(
    "gateway",
    [
        Gateway(fail=True),
        Gateway(text="not json"),
        Gateway(text=json.dumps({"items": SET["items"][:3]})),
    ],
    ids=["unavailable", "unreadable", "incomplete"],
)
def test_a_failed_set_is_skipped_and_the_lesson_untouched(me, gateway):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    assert _run(sessions, gateway, lesson_id, email) == 0
    assessment, _, _ = _assessment_and_approved(sessions, lesson_id)
    assert assessment == []


def test_a_held_section_gives_no_set(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email, reasons=("safety_hold",))

    gateway = Gateway()
    assert _run(sessions, gateway, lesson_id, email) == 0
    assert gateway.calls == 0
