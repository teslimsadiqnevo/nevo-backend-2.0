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
