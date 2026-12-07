"""S1: the lesson page's class-progress read says how many finished, and when.

It carried the class's section-by-section completion and nothing about the
lesson as a whole: the page could not say "12 of 30 finished, opened Monday"
without fetching every child.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from nevo.api.auth import authenticated_principal
from nevo.db.models.account import Class, StudentClassEnrollment, User
from nevo.db.models.frontend_support import LessonAssignment
from nevo.db.models.signal_event import LessonSession
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.teacher_assignments.vocabulary import TeacherAssignmentRole
from tests.intelligence.test_learning_runtime_endpoints import run, start
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

OPENED = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


@pytest.fixture(name="runtime")
def progress_runtime(monkeypatch):
    yield from runtime_fixture.__wrapped__(monkeypatch)


def _class_with_two_children(runtime):
    async def seed():
        async with runtime.sessions.begin() as session:
            classroom = Class(
                school_id=runtime.ids["school"],
                name="Primary 5",
                normalised_name="primary 5",
                academic_session="2026/2027",
            )
            other = User(
                school_id=runtime.ids["school"],
                role="student",
                auth_method="pin",
                first_name="Other",
                status="active",
            )
            session.add_all([classroom, other])
            await session.flush()
            session.add_all(
                [
                    StudentClassEnrollment(
                        student_id=runtime.ids["student"], class_id=classroom.id
                    ),
                    StudentClassEnrollment(student_id=other.id, class_id=classroom.id),
                    TeacherClassAssignment(
                        school_id=runtime.ids["school"],
                        teacher_id=runtime.ids["teacher"],
                        class_id=classroom.id,
                        role=TeacherAssignmentRole.PRIMARY,
                    ),
                    LessonAssignment(
                        lesson_id=runtime.ids["lesson"],
                        student_id=other.id,
                        teacher_id=runtime.ids["teacher"],
                        class_id=classroom.id,
                        available_from=OPENED,
                    ),
                ]
            )
            first = await session.scalar(
                select(LessonAssignment).where(
                    LessonAssignment.student_id == runtime.ids["student"]
                )
            )
            first.class_id = classroom.id
            first.available_from = OPENED + timedelta(days=1)
            return classroom.id

    return run(seed())


def _read(runtime, class_id):
    teacher = AuthPrincipal(user_id=runtime.ids["teacher"], role="teacher", session_id=uuid4())
    runtime.client.app.dependency_overrides[authenticated_principal] = lambda: teacher
    return runtime.client.get(
        f"/api/v1/lessons/{runtime.ids['lesson']}/class-progress",
        params={"classId": str(class_id)},
    )


def test_class_progress_says_how_many_finished_and_when_it_opened(runtime):
    class_id = _class_with_two_children(runtime)
    sitting = start(runtime)

    response = _read(runtime, class_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assignedStudentCount"] == 2
    assert body["finishedStudentCount"] == 0
    assert datetime.fromisoformat(body["openedAt"]) == OPENED

    async def finish():
        async with runtime.sessions.begin() as session:
            row = await session.get(LessonSession, UUID(sitting))
            row.verified_complete_at = datetime.now(UTC)

    run(finish())

    assert _read(runtime, class_id).json()["finishedStudentCount"] == 1
