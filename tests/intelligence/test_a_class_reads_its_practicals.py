"""S63 parts 1 and 2: a class's practicals can be read, and where they live.

A practical was written per lesson section (PUT .../class-practical) and came
back only inside the full lesson read, one lesson at a time, so a class page
had no way to list what its practicals needed. Part 2's answer: the decision
belongs to the lesson section, so every class given the lesson shares it.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from nevo.api.auth import authenticated_principal
from nevo.db.models.account import Class, StudentClassEnrollment
from nevo.db.models.content import LessonSegment
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.teacher_assignments.vocabulary import TeacherAssignmentRole
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def practicals_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        from nevo.api.lesson_review import router

        fixture.client.app.include_router(router)
        yield fixture


def _seed(runtime, *, teach=True):
    async def seed():
        async with runtime.sessions.begin() as session:
            classroom = Class(
                school_id=runtime.ids["school"],
                name="Primary 5",
                normalised_name="primary 5",
                academic_session="2026/2027",
            )
            session.add(classroom)
            await session.flush()
            session.add(
                StudentClassEnrollment(student_id=runtime.ids["student"], class_id=classroom.id)
            )
            if teach:
                session.add(
                    TeacherClassAssignment(
                        school_id=runtime.ids["school"],
                        teacher_id=runtime.ids["teacher"],
                        class_id=classroom.id,
                        role=TeacherAssignmentRole.PRIMARY,
                    )
                )
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            segment.interactive_variant = {
                "steps": [{"instruction": "Fold the paper into five."}],
                "classPractical": {
                    "suitable": True,
                    "materials": ["Paper strips"],
                    "requirements": ["Tables cleared"],
                    "safety": None,
                    "approvedBy": str(runtime.ids["teacher"]),
                    "approvedAt": datetime.now(UTC).isoformat(),
                },
            }
            return classroom.id

    return run(seed())


def _as(runtime, user_id, role):
    principal = AuthPrincipal(user_id=user_id, role=role, session_id=uuid4())
    runtime.client.app.dependency_overrides[authenticated_principal] = lambda: principal


def test_a_teacher_reads_the_practicals_on_a_classs_lessons(runtime):
    class_id = _seed(runtime)
    _as(runtime, runtime.ids["teacher"], "teacher")

    response = runtime.client.get(f"/api/v1/classes/{class_id}/practicals")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["classId"] == str(class_id)
    (entry,) = body["practicals"]
    assert entry["lessonId"] == str(runtime.ids["lesson"])
    assert entry["lessonTitle"] == "Fractions"
    assert entry["segmentId"] == str(runtime.ids["segment"])
    assert entry["suitable"] is True
    assert entry["materials"] == ["Paper strips"]
    assert entry["requirements"] == ["Tables cleared"]


def test_another_teachers_class_and_a_child_are_refused(runtime):
    class_id = _seed(runtime, teach=False)
    _as(runtime, runtime.ids["teacher"], "teacher")
    assert runtime.client.get(f"/api/v1/classes/{class_id}/practicals").status_code == 404

    _as(runtime, runtime.ids["student"], "student")
    assert runtime.client.get(f"/api/v1/classes/{class_id}/practicals").status_code == 403


def test_a_bare_mark_saves(runtime):
    # L121, 2 Dec: the details are optional, so a teacher can mark a
    # practical suitable without listing materials or requirements.
    _seed(runtime)
    _as(runtime, runtime.ids["teacher"], "teacher")

    response = runtime.client.put(
        f"/api/v1/lessons/{runtime.ids['lesson']}/segments/{runtime.ids['segment']}"
        "/class-practical",
        json={"suitable": True},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["suitable"], body["materials"], body["requirements"]) == (True, [], [])
