"""S117: Nevo writes calculation support from the lesson, as a proposal."""

import asyncio
import uuid

import pytest
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _step(step_id, **extra):
    return {"stepId": step_id, "prompt": f"Do {step_id}", "answer": 1, **extra}


def test_each_step_says_what_happened(me, monkeypatch):
    from nevo.api import calculation_support_review as route
    from nevo.db.models.account import School, User
    from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment

    _, _, sessions = me

    async def seed():
        async with sessions.begin() as session:
            school = School(
                name="Support",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"sup-{uuid.uuid4().hex[:8]}",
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
                title="Interest",
                source_type="pdf",
                status="completed",
                segment_count=1,
            )
            session.add(lesson)
            await session.flush()
            parse = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=teacher.id, source_type="pdf"
            )
            session.add(parse)
            await session.flush()
            session.add(
                LessonSegment(
                    lesson_id=lesson.id,
                    parse_run_id=parse.id,
                    segment_key="s1",
                    content_type="calculation",
                    sequence_order=1,
                    body="I = PRT / 100",
                    available_modalities=["interactive"],
                    comprehension_checkpoints=[],
                    calculation_variant={
                        "steps": [
                            _step("a"),
                            _step("b"),
                            _step(
                                "c",
                                conceptExplanation="Already written by the teacher.",
                                supportReviewStatus="approved",
                            ),
                        ]
                    },
                )
            )
            return lesson, teacher

    lesson, teacher = asyncio.run(seed())

    asked = []

    async def write(gateway, lesson, segment, actor_id, wanted):
        asked.append(wanted)
        return {"a": {"conceptExplanation": "Interest is what the bank adds."}}

    monkeypatch.setattr(route.calculation_support, "_write", write)

    async def run():
        async with sessions() as session:
            return await route.generate_calculation_support(
                lesson.id, (lesson, teacher), session, gateway=None
            )

    result = asyncio.run(run())
    outcomes = {item.step_id: item.outcome for item in result.outcomes}
    assert outcomes == {"a": "written", "b": "nothing_usable", "c": "already_supported"}
    statuses = {item.step_id: item.status for item in result.steps}
    assert statuses == {"a": "proposed", "b": "nothing_usable", "c": "approved"}
    proposed = next(item for item in result.steps if item.step_id == "a")
    assert proposed.proposal.concept_explanation == "Interest is what the bank adds."

    # S164: a second call leaves the waiting proposal, and tries nothing again.
    again = {item.step_id: item.outcome for item in asyncio.run(run()).outcomes}
    assert again == {"a": "already_proposed", "b": "nothing_usable", "c": "already_supported"}
    assert asked == [{"a", "b"}]

    async def child_view():
        from nevo.api.lesson_contracts import CalculationStep

        async with sessions() as session:
            segment = await session.scalar(
                select(LessonSegment).where(LessonSegment.lesson_id == lesson.id)
            )
            step = next(s for s in segment.calculation_variant["steps"] if s["stepId"] == "a")
            return step, CalculationStep.model_fields

    stored, fields = asyncio.run(child_view())
    # The proposal is kept apart from what a child's lesson carries.
    assert stored.get("conceptExplanation") is None
    assert "proposed_support" not in fields
