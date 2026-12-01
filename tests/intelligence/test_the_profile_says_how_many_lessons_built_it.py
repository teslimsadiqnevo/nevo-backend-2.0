"""S25: the profile read says how many lessons the profile is built from.

All time, by the backend's own definition of finished (R8): a sitting with a
marked check, judged by us and written to verified_complete_at. A lesson
sat twice counts once; a sitting the app called completed with no marked
answer does not count.
"""

import inspect
from datetime import UTC, datetime
from uuid import uuid4

from nevo.api import product_learning
from nevo.api.response_models import StudentProfileResponse
from nevo.db.models.signal_event import LessonSession
from nevo.intelligence.finished_lessons import completed_lesson_count
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture

runtime = runtime_fixture


def test_finished_lessons_are_counted_once_each_by_our_rule(runtime):
    ids = runtime.ids
    now = datetime.now(UTC)

    async def exercise():
        async with runtime.sessions.begin() as session:
            for verified in (now, now, None):
                session.add(
                    LessonSession(
                        id=uuid4(),
                        student_id=ids["student"],
                        lesson_id=ids["lesson"],
                        started_at=now,
                        completion_status="completed",
                        verified_complete_at=verified,
                    )
                )
        async with runtime.sessions() as session:
            return await completed_lesson_count(session, ids["student"])

    assert run(exercise()) == 1


def test_the_profile_read_carries_it():
    field = StudentProfileResponse.model_fields["completed_lesson_count"]
    assert field.alias == "completedLessonCount"
    assert "completed_lesson_count(session, student_id)" in inspect.getsource(
        product_learning.student_profile
    )
