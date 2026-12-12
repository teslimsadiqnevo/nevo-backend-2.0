"""Hints, guiding questions and a check for every lesson part (Lydia's checklist).

The engine's hint, Socratic help, simpler route and review all need what a
lesson carries; most lessons carried too little. Written as the lesson is
prepared: help never leaks the answer, nothing is written twice, a failure
is never the lesson's, and a school lesson whose checks are signed off is
never touched.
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

LONG = (
    "Diffusion is the spreading of particles from where there are many of them to where "
    "there are few. It happens in gases and liquids because particles move randomly. "
    "A drop of ink in still water slowly colours all of it. Warmer water makes diffusion "
    "faster because the particles move more quickly and collide more often."
)


class Gateway:
    """Answers whatever work it is given; `leak` puts the answer in every hint."""

    def __init__(self, leak=False, fail=False):
        self.leak, self.fail, self.calls = leak, fail, 0

    async def generate(self, request):
        self.calls += 1
        if self.fail:
            raise RuntimeError("model unavailable")
        work = json.loads(request.variables["questions"])
        hint = (
            "Think about which one is the answer: Water"
            if self.leak
            else ("Think about what passes through the membrane.")
        )
        help_rows = [
            {
                "helpId": item["helpId"],
                "hint": hint,
                "guidedQuestions": ["What is a membrane?", "Which particles are small enough?"],
            }
            for item in work["help"]
        ]
        checks = [
            {
                "segmentId": item["segmentId"],
                "check": {
                    "prompt": "Why does ink spread faster in warm water?",
                    "answerType": "single_choice",
                    "options": [
                        {"value": "a", "label": "Particles move more quickly"},
                        {"value": "b", "label": "The ink gets heavier"},
                        {"value": "c", "label": "The water stops moving"},
                    ],
                    "answerKey": "a",
                    "masteryLevel": "application",
                    "explanation": "Warmer particles move and collide more.",
                    "hint": "Think about how temperature changes movement.",
                    "guidedQuestions": [
                        "What does heat do to particles?",
                        "How does movement affect spreading?",
                    ],
                },
            }
            for item in work["newChecks"]
        ]
        text = json.dumps({"help": help_rows, "checks": checks})
        return SimpleNamespace(text=text, fallback_used=False, stop_reason="end_turn")


def _add_part(sessions, lesson_id, body=LONG, content_type="explanatory_text"):
    from nevo.db.models.content import LessonSegment

    async def go():
        async with sessions.begin() as session:
            first = await session.scalar(
                select(LessonSegment).where(LessonSegment.lesson_id == lesson_id)
            )
            part = LessonSegment(
                lesson_id=lesson_id,
                parse_run_id=first.parse_run_id,
                segment_key="s2",
                content_type=content_type,
                sequence_order=2,
                body=body,
                available_modalities=["text"],
                concept_id=first.concept_id,
                comprehension_checkpoints=[],
            )
            session.add(part)
            await session.flush()
            return part.id

    return asyncio.run(go())


def _run(sessions, gateway, lesson_id, email):
    from nevo.content_parsing.check_help import add_check_help
    from nevo.db.models.account import User

    async def go():
        async with sessions() as session:
            actor = await session.scalar(select(User).where(User.email == email))
        return await add_check_help(sessions, gateway, lesson_id, actor.id)

    return asyncio.run(go())


def _parts(sessions, lesson_id):
    from nevo.db.models.content import LessonSegment

    async def go():
        async with sessions() as session:
            rows = await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
            return [(row.id, list(row.comprehension_checkpoints or [])) for row in rows]

    return asyncio.run(go())


def test_every_check_gets_help_and_every_part_a_check(me):  # noqa: F811
    client, mailer, sessions = me
    email, auth = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)
    new_part = _add_part(sessions, lesson_id)

    assert _run(sessions, Gateway(), lesson_id, email) == {"helped": 1, "checks": 1}

    (_, first), (part_id, second) = _parts(sessions, lesson_id)
    assert first[0]["hint"] and len(first[0]["guidedQuestions"]) == 2
    assert part_id == new_part and len(second) == 1
    added = second[0]
    assert added["masteryLevel"] == "application"
    assert added["hint"] and len(added["guidedQuestions"]) == 2
    assert added["conceptId"], "feeds mastery, levels and review"

    # The learner can open the lesson and the new check is delivered.
    started = client.post(f"/api/v1/lessons/{lesson_id}/session", headers=auth, json={})
    assert started.status_code == 201, started.json()
    detail = client.get(f"/api/v1/lessons/{lesson_id}", headers=auth).json()
    assert "Why does ink spread faster" in json.dumps(detail)


def test_help_that_gives_the_answer_away_is_dropped(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    assert _run(sessions, Gateway(leak=True), lesson_id, email)["helped"] == 0
    ((_, checks),) = _parts(sessions, lesson_id)
    assert not checks[0].get("hint")


def test_nothing_is_written_twice(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)
    _add_part(sessions, lesson_id)
    _run(sessions, Gateway(), lesson_id, email)

    again = Gateway()
    assert _run(sessions, again, lesson_id, email) == {"helped": 0, "checks": 0}
    assert again.calls == 0


def test_short_and_calculation_parts_get_no_check(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)
    _add_part(sessions, lesson_id, body="Too short to ask about.")

    assert _run(sessions, Gateway(), lesson_id, email)["checks"] == 0


def test_a_failure_leaves_the_lesson_as_it_was(me):  # noqa: F811
    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)
    before = _parts(sessions, lesson_id)

    assert _run(sessions, Gateway(fail=True), lesson_id, email) == {"helped": 0, "checks": 0}
    assert _parts(sessions, lesson_id) == before


def test_a_signed_off_school_lesson_is_never_touched(me):  # noqa: F811
    from nevo.db.models.account import School
    from nevo.db.models.content import Lesson
    from nevo.db.models.lesson_signoff import LessonReviewSignoff

    client, mailer, sessions = me
    email, _ = _signed_in(client, mailer)
    lesson_id, _, _ = _seed_lesson(sessions, email)

    async def school_and_signoff():
        from uuid import uuid4

        from nevo.db.models.account import User

        async with sessions.begin() as session:
            actor = await session.scalar(select(User).where(User.email == email))
            school = School(
                name="Test School",
                school_code=uuid4().hex[:6].upper(),
                school_url_slug=f"t-{uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            lesson = await session.get(Lesson, lesson_id)
            lesson.school_id = school.id
            session.add(
                LessonReviewSignoff(
                    lesson_id=lesson_id,
                    kind="checks",
                    content_hash="x",
                    approved_by=actor.id,
                    approved_by_name="T",
                    content_snapshot=[],
                )
            )

    asyncio.run(school_and_signoff())
    gateway = Gateway()
    assert _run(sessions, gateway, lesson_id, email) == {"helped": 0, "checks": 0}
    assert gateway.calls == 0
