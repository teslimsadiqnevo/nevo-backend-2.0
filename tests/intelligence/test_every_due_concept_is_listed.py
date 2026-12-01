"""S51: a learner's due concepts, every subject, not just the one nextWork picks."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptScheduling
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

runtime = runtime_fixture


def _schedule(runtime, concept_id, due):
    async def write():
        async with runtime.sessions.begin() as session:
            session.add(
                StudentConceptScheduling(
                    student_id=runtime.ids["student"],
                    concept_id=concept_id,
                    stability=5,
                    difficulty=5,
                    review_count=1,
                    last_review=due - timedelta(days=3),
                    next_review_due=due,
                )
            )

    run(write())


def test_a_due_concept_is_listed_with_where_to_start(runtime):
    now = datetime.now(UTC)
    _schedule(runtime, runtime.ids["concept"], now - timedelta(hours=2))

    response = runtime.client.get("/api/v1/students/me/due-concepts")

    assert response.status_code == 200, response.text
    (item,) = response.json()["concepts"]
    assert item["conceptId"] == str(runtime.ids["concept"])
    assert item["conceptName"] == "Fifths"
    assert item["subject"] == "Maths"
    assert item["lessonId"] == str(runtime.ids["lesson"])
    assert item["segmentId"] == str(runtime.ids["segment"])
    assert item["segmentPosition"] == 0
    assert item["dueAt"]


def test_nothing_due_and_unassigned_concepts_are_left_out(runtime):
    now = datetime.now(UTC)
    _schedule(runtime, runtime.ids["concept"], now + timedelta(days=2))
    stray = uuid4()

    async def unassigned():
        async with runtime.sessions.begin() as session:
            session.add(
                Concept(
                    id=stray,
                    school_id=runtime.ids["school"],
                    name="Not in any lesson",
                    subject="Science",
                    curriculum_position=0.1,
                )
            )

    run(unassigned())
    _schedule(runtime, stray, now - timedelta(days=1))

    response = runtime.client.get("/api/v1/students/me/due-concepts")

    assert response.status_code == 200, response.text
    assert response.json()["concepts"] == []
