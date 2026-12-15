"""ME-K22: a /me lesson's ideas are linked to the learner's earlier ones."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


class Gateway:
    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    async def generate(self, request):
        self.asked.append(request)
        return SimpleNamespace(
            text=json.dumps(self.answer(request)), fallback_used=False, stop_reason="end_turn"
        )


def _learner_with_lessons(sessions, subjects):
    """A /me learner with one lesson and one idea per subject, oldest first."""

    from nevo.db.models.account import User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
    from nevo.db.models.frontend_support import Concept

    async def run():
        async with sessions.begin() as session:
            learner = User(
                role="student",
                status="active",
                auth_method="email_password",
                account_type="individual",
                email=f"me-{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
            )
            session.add(learner)
            await session.flush()
            made = []
            for index, (subject, name) in enumerate(subjects):
                lesson = Lesson(
                    school_id=None,
                    created_by_user_id=learner.id,
                    title=name,
                    subject=subject,
                    source_type="pdf",
                    status="completed",
                    segment_count=1,
                    created_at=datetime.now(UTC) - timedelta(days=len(subjects) - index),
                )
                session.add(lesson)
                await session.flush()
                concept = Concept(lesson_id=lesson.id, name=name, subject=subject)
                session.add(concept)
                parse = ContentParseRun(
                    lesson_id=lesson.id, requested_by_user_id=learner.id, source_type="pdf"
                )
                session.add(parse)
                await session.flush()
                segment = LessonSegment(
                    lesson_id=lesson.id,
                    parse_run_id=parse.id,
                    segment_key="s1",
                    content_type="explanatory_text",
                    sequence_order=1,
                    body=f"All about {name}.",
                    available_modalities=["text"],
                    concept_id=concept.id,
                )
                session.add(segment)
                await session.flush()
                made.append((lesson.id, concept.id, segment.id))
            return learner.id, made

    return asyncio.run(run())


def test_a_new_lesson_waits_on_the_earlier_idea_the_model_names(me):
    from nevo.content_parsing.earlier_ideas import link_earlier_ideas
    from nevo.db.models.frontend_support import Concept
    from nevo.intelligence.learning_runtime import earlier_ideas_to_work_on

    _, _, sessions = me
    learner, made = _learner_with_lessons(
        sessions,
        [("Maths", "Fractions"), ("English", "Nouns"), ("maths", "Adding fractions")],
    )
    (fractions_lesson, fractions, fractions_part), (_, nouns, _), (new_lesson, new, _) = made

    def answer(request):
        offered = json.loads(request.variables["earlier_ideas"])
        # Only the same subject is offered, whatever its capitals.
        assert [item["id"] for item in offered] == [str(fractions)]
        return {"links": [{"ideaId": str(new), "earlierIds": [str(fractions), str(nouns)]}]}

    gateway = Gateway(answer)
    assert asyncio.run(link_earlier_ideas(sessions, gateway, new_lesson, learner)) == 1

    async def read():
        async with sessions() as session:
            concept = await session.get(Concept, new)
            return concept.prerequisite_ids, await earlier_ideas_to_work_on(session, [fractions])

    prerequisites, [idea] = asyncio.run(read())
    assert prerequisites == [str(fractions)]  # nouns was never offered, so it is dropped
    assert idea == {
        "conceptId": str(fractions),
        "conceptName": "Fractions",
        "lessonId": str(fractions_lesson),
        "segmentId": str(fractions_part),
        "segmentPosition": 0,
    }


def test_a_first_lesson_in_a_subject_asks_nothing(me):
    from nevo.content_parsing.earlier_ideas import link_earlier_ideas

    _, _, sessions = me
    learner, [(_, _, _), (lesson, _, _)] = _learner_with_lessons(
        sessions, [("English", "Nouns"), ("Maths", "Fractions")]
    )
    gateway = Gateway(lambda request: {"links": []})

    assert asyncio.run(link_earlier_ideas(sessions, gateway, lesson, learner)) == 0
    assert gateway.asked == []


def test_only_offered_ids_are_kept_and_two_at_most():
    from nevo.content_parsing.earlier_ideas import clean_links

    new = [{"id": str(uuid.uuid4()), "name": "n", "about": ""}]
    earlier = [{"id": str(uuid.uuid4()), "name": str(index)} for index in range(4)]
    payload = {
        "links": [
            {"ideaId": new[0]["id"], "earlierIds": [e["id"] for e in earlier] + ["made-up"]},
            {"ideaId": "not-offered", "earlierIds": [earlier[0]["id"]]},
        ]
    }
    links = clean_links(payload, new, earlier)
    assert links == {uuid.UUID(new[0]["id"]): [earlier[0]["id"], earlier[1]["id"]]}


# -- ME-K35: More support and Fewer steps on a /me calculation ---------------


def _calculation_lesson(sessions, *, school=False):
    from nevo.db.models.account import School, User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment

    async def run():
        async with sessions.begin() as session:
            school_id = None
            if school:
                row = School(
                    name="S",
                    school_code=uuid.uuid4().hex[:8].upper(),
                    school_url_slug=f"s-{uuid.uuid4().hex[:8]}",
                )
                session.add(row)
                await session.flush()
                school_id = row.id
            owner = User(
                school_id=school_id,
                role="teacher" if school else "student",
                status="active",
                auth_method="email_password",
                account_type="school" if school else "individual",
                email=f"c-{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
            )
            session.add(owner)
            await session.flush()
            lesson = Lesson(
                school_id=school_id,
                created_by_user_id=owner.id,
                title="Area",
                subject="Maths",
                source_type="pdf",
                status="completed",
                segment_count=1,
            )
            session.add(lesson)
            await session.flush()
            parse = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=owner.id, source_type="pdf"
            )
            session.add(parse)
            await session.flush()
            segment = LessonSegment(
                lesson_id=lesson.id,
                parse_run_id=parse.id,
                segment_key="s1",
                content_type="calculation",
                sequence_order=1,
                body="A rectangle is 4 m by 3 m. Its area is length times width, 12 square m.",
                available_modalities=["interactive"],
                calculation_variant={
                    "type": "co_construction",
                    "steps": [
                        {"stepId": "s1", "prompt": "What is 4 x 3?", "answer": 12},
                        {
                            "stepId": "s2",
                            "prompt": "Unit?",
                            "answer": "square m",
                            "conceptExplanation": "Kept: a teacher wrote this one already.",
                        },
                    ],
                },
            )
            session.add(segment)
            await session.flush()
            return owner.id, lesson.id, segment.id

    return asyncio.run(run())


SUPPORT = {
    "steps": [
        {
            "stepId": "s1",
            "conceptExplanation": "Area counts the squares inside a shape.",
            "miniSteps": [
                {"id": "m1", "prompt": "How long is it?", "input": "number", "answer": 4},
                {
                    "id": "m2",
                    "prompt": "Which do you do?",
                    "input": "choice",
                    "answer": "times",
                    "options": [
                        {"value": "times", "label": "Multiply"},
                        {"value": "add", "label": "Add"},
                    ],
                },
                {"id": "m3", "prompt": "Unmarkable", "input": "choice", "answer": "x"},
            ],
        },
        {"stepId": "s2", "conceptExplanation": "Would overwrite the teacher's."},
        {"stepId": "made-up", "conceptExplanation": "Not a step of this lesson."},
    ]
}


def test_me_k35_a_me_calculation_gets_support_the_player_shows(me):
    from nevo.api.lesson_contracts import calculation_for_delivery
    from nevo.content_parsing.calculation_support import add_calculation_support
    from nevo.db.models.content import LessonSegment

    _, _, sessions = me
    learner, lesson, segment_id = _calculation_lesson(sessions)
    gateway = Gateway(lambda request: SUPPORT)

    assert asyncio.run(add_calculation_support(sessions, gateway, lesson, learner)) == 1
    [request] = gateway.asked
    assert [step["stepId"] for step in json.loads(request.variables["steps_json"])] == ["s1"]

    async def read():
        async with sessions() as session:
            return (await session.get(LessonSegment, segment_id)).calculation_variant

    delivered = calculation_for_delivery(read_value := asyncio.run(read()), segment_id=segment_id)
    first, second = delivered["steps"]
    assert first["conceptExplanation"] == "Area counts the squares inside a shape."
    assert [mini["id"] for mini in first["miniSteps"]] == ["m1", "m2"]  # m3 can't be marked
    assert all(mini["questionId"] for mini in first["miniSteps"])
    assert read_value["steps"][0]["supportApprovedBy"] == str(learner)
    assert "conceptExplanation" not in second  # a teacher's unapproved text is still withheld
    assert read_value["steps"][1]["conceptExplanation"].startswith("Kept")


def test_me_k35_a_school_calculation_is_left_to_its_teacher(me):
    from nevo.content_parsing.calculation_support import add_calculation_support

    _, _, sessions = me
    teacher, lesson, _ = _calculation_lesson(sessions, school=True)
    gateway = Gateway(lambda request: SUPPORT)

    assert asyncio.run(add_calculation_support(sessions, gateway, lesson, teacher)) == 0
    assert gateway.asked == []
