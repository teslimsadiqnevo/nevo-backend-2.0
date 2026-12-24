"""Practice through the real tables: written, approved, offered, marked."""

from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select

from nevo.api.practice import router
from nevo.content_parsing import practice
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.practice import PracticeAttempt, PracticeItem
from tests.content_parsing.test_practice import CHOOSE, ORDER
from tests.intelligence.test_a_class_reads_its_practicals import _as
from tests.intelligence.test_learning_runtime_endpoints import run
from tests.intelligence.test_learning_runtime_endpoints import runtime as runtime_fixture


@pytest.fixture(name="runtime")
def practice_runtime(monkeypatch):
    for fixture in runtime_fixture.__wrapped__(monkeypatch):
        fixture.client.app.include_router(router)
        yield fixture

        async def clear(fixture=fixture):
            async with fixture.sessions.begin() as session:
                await session.execute(
                    delete(PracticeItem).where(PracticeItem.lesson_id == fixture.ids["lesson"])
                )

        run(clear())


def _seed(runtime, *, approve=True):
    """Through the real store, as the worker does."""

    async def seed():
        async with runtime.sessions() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
        kept = [(segment, practice.clean_item(row)) for row in (ORDER, CHOOSE)]
        added = await practice._store(runtime.sessions, runtime.ids["lesson"], kept)
        again = await practice._store(runtime.sessions, runtime.ids["lesson"], kept)
        assert (added, again) == (2, 0)
        async with runtime.sessions.begin() as session:
            lesson = await session.get(Lesson, runtime.ids["lesson"])
            rows = list(
                await session.scalars(
                    select(PracticeItem).where(PracticeItem.lesson_id == lesson.id)
                )
            )
            if lesson.school_id is not None:
                assert {row.status for row in rows} == {"pending_review"}
            if approve:
                for row in rows:
                    row.status = "approved"
            return {row.kind: row.id for row in rows}

    return run(seed())


def _url(runtime):
    return f"/api/v1/students/me/lessons/{runtime.ids['lesson']}/practice"


def _answer(runtime, item_id, answer, attempt=None):
    response = runtime.client.post(
        f"{_url(runtime)}/{item_id}/answer",
        json={"clientAttemptId": str(attempt or uuid4()), "answer": answer},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _offered(runtime):
    response = runtime.client.get(_url(runtime))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_nothing_is_offered_before_a_teacher_approves(runtime):
    assert _offered(runtime) == []
    _seed(runtime, approve=False)
    assert _offered(runtime) == []


def test_execution_then_two_misses_then_right_then_the_scenario(runtime):
    ids = _seed(runtime)
    (first,) = _offered(runtime)
    assert first["itemId"] == str(ids["execution"])
    assert first["done"] is False and "answer" not in first
    right = [practice._part_id(text) for text in ORDER["parts"]]
    wrong = list(reversed(right))

    attempt = uuid4()
    miss = _answer(runtime, first["itemId"], wrong, attempt)
    assert miss["correct"] is False
    assert miss["rightAnswer"] is None and miss["explanation"] is None
    # The same attempt again is the same attempt, not a second miss.
    assert _answer(runtime, first["itemId"], wrong, attempt)["rightAnswer"] is None
    second = _answer(runtime, first["itemId"], wrong)
    assert second["rightAnswer"] == right and second["explanation"]
    assert second["next"]["kind"] == "execution"

    done = _answer(runtime, first["itemId"], right)
    assert done["correct"] is True and done["next"]["kind"] == "scenario"
    (now,) = _offered(runtime)
    assert now["kind"] == "scenario"


def test_an_edited_section_is_not_served_its_old_item(runtime):
    _seed(runtime)
    assert len(_offered(runtime)) == 1

    async def edit(text):
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            before, segment.body = segment.body, text
            return before

    before = run(edit("Something else entirely, now that the teacher has rewritten it."))
    assert _offered(runtime) == []
    run(edit(before))
    assert len(_offered(runtime)) == 1


def test_an_item_of_another_lesson_or_a_withdrawn_one_is_not_found(runtime):
    ids = _seed(runtime)

    async def withdraw():
        async with runtime.sessions.begin() as session:
            (await session.get(PracticeItem, ids["execution"])).status = "withdrawn"

    run(withdraw())
    for item in (ids["execution"], uuid4()):
        response = runtime.client.post(
            f"{_url(runtime)}/{item}/answer",
            json={"clientAttemptId": str(uuid4()), "answer": "x"},
        )
        assert response.status_code == 404

    async def attempts():
        async with runtime.sessions() as session:
            return await session.scalar(
                select(func.count(PracticeAttempt.id)).where(
                    PracticeAttempt.item_id == ids["execution"]
                )
            )

    assert run(attempts()) == 0


def test_a_teacher_reads_the_answers_approves_what_they_saw_and_withdraws(runtime):
    ids = _seed(runtime, approve=False)
    base = f"/api/v1/lessons/{runtime.ids['lesson']}/practice"
    assert runtime.client.get(f"{base}/review").status_code in {403, 404}

    _as(runtime, runtime.ids["teacher"], "teacher")
    review = runtime.client.get(f"{base}/review")
    assert review.status_code == 200, review.text
    assert review.json()["pending"] == 2
    assert all(item["answer"] and item["explanation"] for item in review.json()["items"])
    approved = runtime.client.post(f"{base}/approve", json={"itemIds": [str(ids["execution"])]})
    assert approved.status_code == 200, approved.text
    assert approved.json()["pending"] == 1

    _as(runtime, runtime.ids["student"], "student")
    (offered,) = _offered(runtime)
    assert offered["itemId"] == str(ids["execution"])
    assert runtime.client.post(f"{base}/{ids['execution']}/withdraw").status_code in {403, 404}

    _as(runtime, runtime.ids["teacher"], "teacher")
    assert runtime.client.post(f"{base}/{ids['execution']}/withdraw").status_code == 200
    _as(runtime, runtime.ids["student"], "student")
    assert _offered(runtime) == []
