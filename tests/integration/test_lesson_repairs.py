"""The lesson repair worker: finds, repairs, records, and can put it back."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from nevo.ai_gateway.errors import AiGatewayError
from nevo.api import lesson_repairs as api
from nevo.content_parsing import repair
from nevo.content_parsing.service import ContentParsingService
from nevo.db.models.account import User
from nevo.db.models.content import ContentParseRun, Lesson, LessonKeyPoint, LessonSegment
from nevo.db.models.lesson_repair import LessonRepair
from nevo.db.models.product import LessonProgress, LessonQuestionAttempt, UploadJob
from nevo.db.models.signal_event import LessonSession
from tests.content_parsing.test_checkpoint_storage_runtime import URL, setup

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

STEPS = [
    {
        "stepId": "s1",
        "prompt": "Add the masses in CaCO3: 40 + 12 + 48",
        "expectedInput": "numeric",
        "answer": 100,
        "unit": "g/mol",
        "hint": "Add them in order.",
    },
    {
        "stepId": "s2",
        "prompt": "Divide the mass by the molar mass: 60 / 100",
        "expectedInput": "numeric",
        "answer": 0.6,
        "hint": "Use n = m / M.",
    },
]
VARIANT = {"steps": STEPS, "answer": 0.6, "expression": "60 / 100", "completionStatement": "Done."}
RAW = (
    "A mole is the amount of a substance that holds 6 of the counting units we use. "
    "The molar mass of a substance is the mass of one mole of it, measured in grams. "
    "To find the moles in a sample, divide the mass of the sample by its molar mass."
)
PARTS = [
    {
        "title": "What a mole is",
        "content_type": "explanatory_text",
        "body": RAW.split(" To find")[0],
        "comprehension_checkpoints": [
            {
                "prompt": "What is molar mass?",
                "conceptName": "Molar mass",
                "options": ["The mass of one mole", "A colour"],
                "answerKey": "The mass of one mole",
            }
        ],
    },
    {
        "title": "Finding moles",
        "content_type": "explanatory_text",
        "body": "To find" + RAW.split(" To find")[1],
    },
]


class Gateway:
    """Answers by prompt; the checker says what ``says`` holds."""

    def __init__(self, says=(100, 0.6), variant=VARIANT, parts=PARTS, error=None, whole=0.6):
        self.whole = whole
        self.says, self.variant, self.parts, self.error = says, variant, parts, error
        self.asked = []

    async def generate(self, request):
        self.asked.append(request)
        if self.error:
            raise self.error
        if request.prompt_name == repair.WRITE_PROMPT:
            answer = {"calculation_variant": self.variant}
        elif request.prompt_name == repair.QUESTION_PROMPT:
            # Answered from the question alone: the steps would suggest it.
            assert set(request.variables) == {"section_text", "source_text"}
            answer = {"asked_for": "moles", "clear": self.whole is not None, "answer": self.whole}
        elif request.prompt_name == repair.CHECK_PROMPT:
            shown = json.loads(request.variables["steps_json"])
            assert all("answer" not in step for step in shown)
            answer = {
                "steps": [
                    {"stepId": step["stepId"], "answer": said, "problem": None}
                    for step, said in zip(shown, self.says, strict=False)
                ]
            }
        elif request.prompt_name == "content_parse.default":
            answer = {"title": "The mole", "segments": self.parts}
        else:
            raise AiGatewayError("no extras in this test")
        return SimpleNamespace(
            text=json.dumps(answer), fallback_used=False, stop_reason="end_turn", call_id=None
        )

    def names(self):
        return [request.prompt_name for request in self.asked]


def run(scenario, gateway=None, *, own=True):
    """``scenario(sessions, lesson, sweep)`` on a lesson with both faults."""

    gateway = gateway or Gateway()

    async def main():
        engine, sessions, teacher_id, school_id = await setup()
        parser = ContentParsingService(repository=SimpleNamespace(), ai_gateway=gateway)
        try:
            async with sessions.begin() as session:
                if own:
                    owner = User(
                        id=uuid4(),
                        role="student",
                        status="active",
                        auth_method="email_password",
                        account_type="individual",
                        email=f"me-{uuid4().hex[:8]}@nevolearning-tests.com",
                    )
                    session.add(owner)
                    await session.flush()
                    teacher_id = owner.id
                lesson = Lesson(
                    id=uuid4(),
                    school_id=None if own else school_id,
                    created_by_user_id=teacher_id,
                    title="The mole concept",
                    source_type="pdf",
                    status="completed_with_review",
                    segment_count=3,
                )
                session.add(lesson)
                await session.flush()
                parse = ContentParseRun(
                    lesson_id=lesson.id, requested_by_user_id=teacher_id, source_type="pdf"
                )
                session.add(parse)
                await session.flush()
                for order, (key, kind, body, reasons) in enumerate(
                    (
                        ("raw", "explanatory_text", RAW, ["deterministic_parse_used"]),
                        (
                            "sum",
                            "calculation",
                            "How many moles are in 60 g of CaCO3?",
                            [
                                "calculation_segment_has_no_interactive_delivery",
                                "calculation_variant_missing_answer",
                            ],
                        ),
                        ("fine", "explanatory_text", "A section that works.", []),
                    ),
                    start=1,
                ):
                    session.add(
                        LessonSegment(
                            lesson_id=lesson.id,
                            parse_run_id=parse.id,
                            segment_key=key,
                            content_type=kind,
                            sequence_order=order,
                            title=key,
                            body=body,
                            available_modalities=["text"],
                            review_reasons=reasons,
                            needs_review=bool(reasons),
                        )
                    )
                session.add(
                    UploadJob(
                        id=uuid4(),
                        school_id=lesson.school_id,
                        requested_by_id=teacher_id,
                        scope="lesson",
                        filename="mole.pdf",
                        status="ready",
                        structure={
                            "lessonId": str(lesson.id),
                            "segments": [{"segmentKey": "raw", "title": "raw"}],
                            "lessons": [{"segmentIds": ["raw", "sum", "fine"]}],
                        },
                    )
                )

            async def sweep():
                return await repair.sweep(sessions, parser, lesson_id=lesson.id, extras=False)

            await scenario(sessions, lesson, sweep)
        finally:
            await engine.dispose()

    asyncio.run(main())
    return gateway


async def sections(sessions, lesson):
    async with sessions() as session:
        return list(
            await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson.id)
                .order_by(LessonSegment.sequence_order)
            )
        )


async def records(sessions, lesson):
    async with sessions() as session:
        rows = await session.scalars(
            select(LessonRepair).where(LessonRepair.lesson_id == lesson.id)
        )
        return {row.kind: row for row in rows}


async def structure(sessions, lesson):
    async with sessions() as session:
        return await session.scalar(
            select(UploadJob.structure).where(
                UploadJob.structure["lessonId"].astext == str(lesson.id)
            )
        )


def test_a_me_lesson_is_repaired_in_place_and_each_fault_recorded():
    async def scenario(sessions, lesson, sweep):
        fine = (await sections(sessions, lesson))[2]
        assert (await sweep()).repaired == 2
        now = await sections(sessions, lesson)
        assert [item.sequence_order for item in now] == [1, 2, 3, 4]
        assert [item.title for item in now] == ["What a mole is", "Finding moles", "sum", "fine"]
        first, second, sums, last = now
        assert first.segment_key == "raw" and first.comprehension_checkpoints[0]["conceptId"]
        assert first.concept_id and second.concept_id and second.reading_chunks
        assert "deterministic_parse_used" not in [*first.review_reasons, *second.review_reasons]
        assert [step["answer"] for step in sums.calculation_variant["steps"]] == [100, 0.6]
        assert sums.available_modalities == ["interactive"] and sums.review_reasons == []
        assert (last.id, repair.snapshot(last)) == (fine.id, repair.snapshot(fine))
        kept = await records(sessions, lesson)
        assert {row.status for row in kept.values()} == {"repaired"}
        assert kept["calculation_steps"].cause == "calculation_variant_missing_answer"
        assert kept["raw_text"].before["body"] == RAW
        # Confirming the upload keeps the new section.
        built = await structure(sessions, lesson)
        assert built["lessons"][0]["segmentIds"] == ["raw", second.segment_key, "sum", "fine"]
        assert built["segments"][0]["title"] == "What a mole is"

    run(scenario)


def test_undo_gives_back_exactly_what_was_there():
    async def scenario(sessions, lesson, sweep):
        before = [repair.snapshot(item) for item in await sections(sessions, lesson)]
        built = await structure(sessions, lesson)
        await sweep()
        async with sessions.begin() as session:
            for row in await session.scalars(
                select(LessonRepair).where(LessonRepair.lesson_id == lesson.id)
            ):
                await repair.undo(session, row, now=datetime.now(UTC))
        after = await sections(sessions, lesson)
        assert [repair.snapshot(item) for item in after] == before
        assert [item.sequence_order for item in after] == [1, 2, 3]
        assert await structure(sessions, lesson) == built
        # An undone repair is not made again.
        assert (await sweep()) == repair.Swept()

    run(scenario)


def test_steps_the_second_working_out_disagrees_with_are_never_shown():
    async def scenario(sessions, lesson, sweep):
        result = await sweep()
        assert (result.repaired, result.failed) == (1, 1)
        assert (await sections(sessions, lesson))[2].calculation_variant is None
        assert (await records(sessions, lesson))["calculation_steps"].note == "steps_did_not_agree"

    gateway = run(scenario, Gateway(says=(100, 0.7)))
    assert gateway.names().count(repair.WRITE_PROMPT) == 1


@pytest.mark.parametrize("whole,note", [(0.4, "not_what_was_asked"), (None, "no_single_answer")])
def test_right_sums_that_miss_the_question_are_never_shown(whole, note):
    """1 Jan: a heat balance was repaired to end at the heat left over."""

    async def scenario(sessions, lesson, sweep):
        assert (await sweep()).failed == 1
        sums = next(i for i in await sections(sessions, lesson) if i.segment_key == "sum")
        assert sums.calculation_variant is None
        assert (await records(sessions, lesson))["calculation_steps"].note == note

    gateway = run(scenario, Gateway(whole=whole))
    assert repair.CHECK_PROMPT not in gateway.names()


def test_a_failure_is_tried_once():
    async def scenario(sessions, lesson, sweep):
        assert (await sweep()).failed == 2
        assert (await sweep()) == repair.Swept()

    made_up = [{**PARTS[0], "body": RAW + " There are 602 of them."}]
    gateway = run(scenario, Gateway(variant=None, parts=made_up))
    assert len(gateway.asked) == 2


def test_an_outage_is_not_a_try_until_the_third():
    async def scenario(sessions, lesson, sweep):
        assert (await sweep()).waiting == 2
        assert (await sweep()).waiting == 2
        assert (await sweep()).failed == 2
        assert (await sweep()) == repair.Swept()

    run(scenario, Gateway(error=AiGatewayError("down")))


def test_a_started_lesson_keeps_its_text_but_an_unanswered_sum_gets_its_steps():
    async def scenario(sessions, lesson, sweep):
        async with sessions.begin() as session:
            session.add(LessonProgress(student_id=lesson.created_by_user_id, lesson_id=lesson.id))
        result = await sweep()
        assert (result.repaired, result.dismissed) == (1, 1)
        assert (await sections(sessions, lesson))[0].body == RAW
        assert (await records(sessions, lesson))["raw_text"].note == "lesson_started"

    gateway = run(scenario)
    assert "content_parse.default" not in gateway.names()


def test_a_section_left_alone_does_not_use_up_a_place(monkeypatch):
    monkeypatch.setattr(repair, "PER_SWEEP", 1)

    async def scenario(sessions, lesson, sweep):
        async with sessions.begin() as session:
            session.add(LessonProgress(student_id=lesson.created_by_user_id, lesson_id=lesson.id))
            raw = await session.scalar(
                select(LessonSegment.id).where(
                    LessonSegment.lesson_id == lesson.id, LessonSegment.segment_key == "raw"
                )
            )
            session.add(
                LessonRepair(
                    lesson_id=lesson.id,
                    segment_id=raw,
                    kind="raw_text",
                    cause="deterministic_parse_used",
                    found_at=datetime.now(UTC) + timedelta(minutes=1),
                )
            )
        result = await sweep()
        assert (result.dismissed, result.repaired) == (1, 1)

    run(scenario)


def test_a_section_a_learner_answered_in_is_never_changed():
    async def scenario(sessions, lesson, sweep):
        await sweep()
        rows = await sections(sessions, lesson)
        sums = next(item for item in rows if item.segment_key == "sum")
        async with sessions.begin() as session:
            sitting = LessonSession(
                id=uuid4(),
                student_id=lesson.created_by_user_id,
                lesson_id=lesson.id,
                started_at=datetime.now(UTC),
            )
            session.add(sitting)
            await session.flush()
            session.add(
                LessonQuestionAttempt(
                    student_id=lesson.created_by_user_id,
                    lesson_id=lesson.id,
                    session_id=sitting.id,
                    segment_id=sums.id,
                    question_id="s1",
                    source="calculation",
                    attempt_number=1,
                    question_snapshot={},
                    answer=100,
                )
            )
        async with sessions() as session:
            row = await session.get(
                LessonRepair, (await records(sessions, lesson))["calculation_steps"].id
            )
            with pytest.raises(repair.RepairConflict, match="section_has_learner_work"):
                await repair.undo(session, row, now=datetime.now(UTC))

    run(scenario)


def test_a_school_lesson_waits_for_its_teacher():
    async def scenario(sessions, lesson, sweep):
        assert (await sweep()).proposed == 2
        assert [item.title for item in await sections(sessions, lesson)] == ["raw", "sum", "fine"]
        async with sessions() as session:
            reviewer = (
                await session.get(Lesson, lesson.id),
                await session.get(User, lesson.created_by_user_id),
            )
            seen = await api.read_lesson_repairs(lesson.id, reviewer, session)
            by_kind = {item.kind: item for item in seen.repairs}
            assert by_kind["raw_text"].before.body == RAW and len(by_kind["raw_text"].after) == 2

        async def decide(kind, action):
            async with sessions() as session:
                actor = await session.get(User, lesson.created_by_user_id)
                return await api.decide_lesson_repair(
                    lesson.id, by_kind[kind].repair_id, action, (lesson, actor), session
                )

        with pytest.raises(HTTPException) as early:
            await decide("raw_text", "undo")
        assert early.value.detail["code"] == "repair_not_applied"
        answer = await decide("raw_text", "approve")
        assert {item.kind: item.status for item in answer.repairs} == {
            "raw_text": "repaired",
            "calculation_steps": "proposed",
        }
        await decide("calculation_steps", "dismiss")
        with pytest.raises(HTTPException) as again:
            await decide("calculation_steps", "approve")
        assert again.value.detail["code"] == "repair_already_decided"
        rows = await sections(sessions, lesson)
        assert [item.title for item in rows] == ["What a mole is", "Finding moles", "sum", "fine"]
        assert rows[2].calculation_variant is None
        assert (await records(sessions, lesson))["raw_text"].decided_by == lesson.created_by_user_id

    run(scenario, own=False)


def test_a_proposal_for_a_section_the_teacher_edited_is_refused():
    async def scenario(sessions, lesson, sweep):
        await sweep()
        async with sessions.begin() as session:
            row = await session.scalar(
                select(LessonSegment).where(
                    LessonSegment.lesson_id == lesson.id, LessonSegment.segment_key == "raw"
                )
            )
            row.body = "The teacher's own words."
        async with sessions() as session:
            found = await session.get(
                LessonRepair, (await records(sessions, lesson))["raw_text"].id
            )
            with pytest.raises(repair.RepairConflict, match="section_changed"):
                await repair.apply(session, found, now=datetime.now(UTC))

    run(scenario, own=False)


def test_key_points_follow_the_new_text():
    async def scenario(sessions, lesson, sweep):
        await sweep()
        async with sessions() as session:
            points = list(
                await session.scalars(
                    select(LessonKeyPoint.extracted_text).where(
                        LessonKeyPoint.lesson_id == lesson.id
                    )
                )
            )
        assert points == ["Divide mass by molar mass."]

    parts = [PARTS[0], {**PARTS[1], "text_variant": {"keyPoints": ["Divide mass by molar mass."]}}]
    run(scenario, Gateway(parts=parts))


def test_a_cause_in_several_new_lessons_is_told_once():
    async def scenario(sessions, lesson, sweep):
        cause, told = f"test_{uuid4().hex[:8]}", []

        async def alert(subject, lines):
            told.append(subject)

        async with sessions.begin() as session:
            parse_id = await session.scalar(
                select(ContentParseRun.id).where(ContentParseRun.lesson_id == lesson.id)
            )
            for _ in range(repair.RECURRING_LESSONS):
                other = Lesson(
                    id=uuid4(),
                    created_by_user_id=lesson.created_by_user_id,
                    title="Another",
                    source_type="pdf",
                    status="completed",
                )
                session.add(other)
                await session.flush()
                part = LessonSegment(
                    id=uuid4(),
                    lesson_id=other.id,
                    parse_run_id=parse_id,
                    segment_key="s",
                    content_type="calculation",
                    sequence_order=1,
                    body="A sum.",
                    available_modalities=["text"],
                )
                session.add(part)
                await session.flush()
                session.add(
                    LessonRepair(
                        lesson_id=other.id,
                        segment_id=part.id,
                        kind="calculation_steps",
                        cause=cause,
                        status="failed",
                    )
                )
        now = datetime.now(UTC)
        await repair.tell_of_recurring(sessions, alert, now=now)
        await repair.tell_of_recurring(sessions, alert, now=now + timedelta(hours=12))
        assert [subject for subject in told if cause in subject] == [
            f"The same lesson fault keeps coming back: {cause}"
        ]
        async with sessions.begin() as session:
            await session.execute(delete(LessonRepair).where(LessonRepair.cause == cause))

    run(scenario)


def test_an_uploads_extras_and_practice_wait_on_one_repair(monkeypatch):
    from nevo.ai_gateway.service import AiGatewayService
    from nevo.content_parsing.upload_worker import UploadParsingWorker

    ran = []

    async def slow(sessions, parser, *, lesson_id, extras):
        await asyncio.sleep(0.01)
        ran.append((lesson_id, extras))
        raise RuntimeError("never the upload's failure")

    monkeypatch.setattr(repair, "sweep", slow)

    async def scenario():
        worker = UploadParsingWorker.__new__(UploadParsingWorker)
        worker.sessions, worker.extras = None, set()
        worker.parser = SimpleNamespace(_ai_gateway=AiGatewayService.__new__(AiGatewayService))
        parsed = SimpleNamespace(lesson_id=uuid4())
        await asyncio.gather(worker._repaired(parsed), worker._repaired(parsed))
        assert ran == [(parsed.lesson_id, False)] and not worker.extras

    asyncio.run(scenario())


def test_the_repair_check_runs_every_twelve_hours():
    from nevo.ops.scheduled_jobs import build_scheduled_jobs

    jobs = build_scheduled_jobs(
        sessions=None,
        retention_service=None,
        scheduler_service=None,
        sso_service=None,
        issuance_service=None,
        content_parsing_service=None,
    )
    assert {job.name: job.interval for job in jobs}["lessons.repair"] == timedelta(hours=12)
