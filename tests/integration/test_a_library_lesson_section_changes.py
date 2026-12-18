"""S152: remove, merge or split a section of a lesson already in the library."""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _lesson(sessions):
    from nevo.db.models.account import School, User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonKeyPoint, LessonSegment
    from nevo.db.models.lesson_signoff import LessonReviewSignoff

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Sections",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"sec-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            teacher = User(
                school_id=school.id,
                role="teacher",
                status="active",
                auth_method="email_password",
                first_name="Tolu",
                email=f"t-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(teacher)
            await session.flush()
            lesson = Lesson(
                school_id=school.id,
                created_by_user_id=teacher.id,
                title="Heat",
                source_type="pdf",
                status="completed",
                segment_count=3,
            )
            session.add(lesson)
            await session.flush()
            parse = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=teacher.id, source_type="pdf"
            )
            session.add(parse)
            await session.flush()
            ids = []
            for order, body in enumerate(
                ["Heat moves.\n\nMetal conducts it.\n\nWood does not.", "Air insulates.", "End."],
                start=1,
            ):
                segment = LessonSegment(
                    lesson_id=lesson.id,
                    parse_run_id=parse.id,
                    segment_key=f"s{order}",
                    content_type="explanatory_text",
                    sequence_order=order,
                    body=body,
                    available_modalities=["text", "visual"],
                    visual_variant={"imageUrl": "https://example.invalid/x.png"},
                    comprehension_checkpoints=[{"id": f"q{order}", "prompt": "?"}],
                )
                session.add(segment)
                await session.flush()
                ids.append(segment.id)
            session.add(
                LessonKeyPoint(
                    lesson_id=lesson.id,
                    segment_id=ids[1],
                    position=1,
                    extracted_text="Air insulates.",
                    source_text="Air insulates.",
                    confidence="high",
                    review_state="settled",
                )
            )
            session.add(
                LessonReviewSignoff(
                    lesson_id=lesson.id,
                    kind="checks",
                    approved_by=teacher.id,
                    approved_by_name="Tolu",
                    approved_at=datetime.now(UTC),
                    content_hash="x",
                    content_snapshot={},
                )
            )
            return teacher.id, lesson.id, ids

    return asyncio.run(run())


def _client(sessions, teacher_id):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.segment_edits import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=teacher_id, role="teacher", session_id=uuid.uuid4()
    )
    return app


def _call(app, method, url, **kwargs):
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(go())


def _rows(sessions, lesson_id):
    from nevo.db.models.content import LessonKeyPoint, LessonSegment
    from nevo.db.models.lesson_signoff import LessonReviewSignoff

    async def read():
        async with sessions() as session:
            segments = list(
                await session.scalars(
                    select(LessonSegment)
                    .where(LessonSegment.lesson_id == lesson_id)
                    .order_by(LessonSegment.sequence_order)
                )
            )
            points = list(
                await session.scalars(
                    select(LessonKeyPoint).where(LessonKeyPoint.lesson_id == lesson_id)
                )
            )
            live = await session.scalar(
                select(LessonReviewSignoff.id).where(
                    LessonReviewSignoff.lesson_id == lesson_id,
                    LessonReviewSignoff.invalidated_at.is_(None),
                )
            )
            return segments, points, live

    return asyncio.run(read())


def test_split_merge_and_remove(me):
    _, _, sessions = me
    teacher_id, lesson_id, (first, second, third) = _lesson(sessions)
    app = _client(sessions, teacher_id)
    base = f"/api/v1/lessons/{lesson_id}/segments"

    split = _call(app, "POST", f"{base}/{first}/split", json={"afterParagraph": 1})
    assert split.status_code == 200, split.text
    new_id = split.json()["newSegmentId"]
    segments, _, live = _rows(sessions, lesson_id)
    assert [s.body for s in segments] == [
        "Heat moves.",
        "Metal conducts it.\n\nWood does not.",
        "Air insulates.",
        "End.",
    ]
    assert str(segments[1].id) == new_id
    assert segments[0].visual_variant is None and segments[0].needs_review
    assert segments[0].comprehension_checkpoints == [{"id": "q1", "prompt": "?"}]
    assert live is None

    merged = _call(app, "POST", f"{base}/{new_id}/merge-next")
    assert merged.status_code == 200, merged.text
    segments, points, _ = _rows(sessions, lesson_id)
    assert [s.sequence_order for s in segments] == [1, 2, 3]
    assert segments[1].body == "Metal conducts it.\n\nWood does not.\n\nAir insulates."
    assert [q["id"] for q in segments[1].comprehension_checkpoints] == ["q2"]
    (point,) = points
    assert point.segment_id == segments[1].id and point.review_state.value == "unsure"

    removed = _call(app, "DELETE", f"{base}/{third}")
    assert removed.status_code == 200, removed.text
    segments, _, _ = _rows(sessions, lesson_id)
    assert [s.sequence_order for s in segments] == [1, 2]

    assert _call(app, "POST", f"{base}/{segments[1].id}/merge-next").status_code == 422
    assert (
        _call(app, "POST", f"{base}/{first}/split", json={"afterParagraph": 1}).status_code == 422
    )
    assert second  # merged away above; its id no longer resolves
    assert _call(app, "DELETE", f"{base}/{second}").status_code == 404
