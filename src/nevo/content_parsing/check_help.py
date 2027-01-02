"""Hints, guiding questions and a check for every lesson part (Lydia's checklist).

12 Dec. The engine offers a hint at a stall and guiding questions after
misses (checklist 8 and 9), and struggle, success, a simpler route and
spaced review all run on check answers (2, 6, 7, 10, 23). All of it reads
what the lesson carries, and production showed most lessons carrying too
little: 128 of 488 checks with a hint, and 106 of 137 recent explanation
parts with no check at all.

So as a lesson is prepared, and once over existing lessons with
scripts/backfill_check_help.py, this writes:

- a hint and two or three guiding questions for each check that lacks them,
  in-lesson and after-lesson alike;
- one check for each explanation or worked-example part that has none,
  already carrying its level, hint and guiding questions.

Same pattern as transfer_sets: optional (a failure is logged and skipped,
never the lesson's), never over what is there, and never into a school
lesson whose checks a teacher has signed off, because changing the checks
would lapse that sign-off. On /me the learner's own sign-off approves the
new checks and any guided steps, as for everything else they upload; in a
school they wait for the teacher with the rest of the checks.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

PROMPT_NAME = "content_check_help.default"
#: Lesson parts per model call, and calls at once.
PARTS_PER_CALL = 12
CONCURRENCY = 2
#: New checks per lesson, at most, and the shortest part that gets one.
MAX_NEW_CHECKS = 20
MIN_WORDS = 40
#: Longest hint or guiding question kept.
MAX_HELP_CHARS = 220
NEEDS_A_CHECK = frozenset({"explanatory_text", "worked_example"})
LEVELS = frozenset({"knowledge", "application"})


def _lacks_help(check: dict[str, Any]) -> bool:
    return not str(check.get("hint") or "").strip() or not check.get("guidedQuestions")


def _answer_texts(check: dict[str, Any]) -> list[str]:
    """What would give the answer away if a hint said it."""

    key = check.get("answerKey")
    keys = key if isinstance(key, list) else [key]
    texts = [str(value) for value in keys if value is not None]
    for option in check.get("options") or []:
        if isinstance(option, dict) and option.get("value") in keys:
            texts.append(str(option.get("label") or ""))
    texts += [str(value) for value in check.get("acceptedAnswers") or []]
    return [text.casefold().strip() for text in texts if len(text.strip()) >= 3]


def clean_help(row: Any, check: dict[str, Any]) -> dict[str, Any] | None:
    """A validated hint and guiding questions for this check, or None."""

    if not isinstance(row, dict):
        return None
    hint = str(row.get("hint") or "").strip()
    questions = [
        str(question).strip()
        for question in row.get("guidedQuestions") or []
        if isinstance(question, str) and question.strip()
    ]
    if not hint or not 2 <= len(questions) <= 3 or len(set(questions)) != len(questions):
        return None
    if any(len(text) > MAX_HELP_CHARS for text in [hint, *questions]):
        return None
    answers = _answer_texts(check)
    if any(answer in text.casefold() for answer in answers for text in [hint, *questions]):
        return None
    from nevo.safety.child_wording import find

    if any(find(text) for text in [hint, *questions]):
        return None
    return {"hint": hint, "guidedQuestions": questions}


def clean_check(row: Any, segment: Any) -> dict[str, Any] | None:
    """A validated new check for this part, in stored shape, or None."""

    from nevo.api.lesson_contracts import checkpoint_payloads

    if not isinstance(row, dict) or not isinstance(row.get("check"), dict):
        return None
    raw = dict(row["check"])
    if raw.get("masteryLevel") not in LEVELS or raw.get("answerType") != "single_choice":
        return None
    help_ = clean_help(raw, raw)
    if help_ is None:
        return None
    raw.update(help_)
    raw["id"] = f"auto-{uuid4().hex[:10]}"
    raw.pop("guidedSteps", None)
    raw.pop("guidedStepsReviewStatus", None)
    try:
        (stored,) = checkpoint_payloads(
            [raw], segment_key=segment.segment_key, concept_id=segment.concept_id, strict=True
        )
    except (ValueError, TypeError, KeyError):
        return None
    check: dict[str, Any] = dict(stored)
    options = {str(option.get("value")) for option in check.get("options") or []}
    if len(options) < 3 or str(check.get("answerKey")) not in options:
        return None
    check["generatedBy"] = "check_help"
    return check


async def add_check_help(
    sessions: async_sessionmaker[AsyncSession],
    gateway: Any,
    lesson_id: UUID,
    actor_id: UUID,
    *,
    new_checks: bool = True,
) -> dict[str, int]:
    """Write missing help and checks for a lesson; return what was added."""

    from nevo.db.models.content import Lesson, LessonSegment

    async with sessions() as session:
        lesson = await session.get(Lesson, lesson_id)
        if lesson is None or await _signed_off(session, lesson):
            return {"helped": 0, "checks": 0}
        segments = list(
            await session.scalars(
                select(LessonSegment)
                .where(LessonSegment.lesson_id == lesson_id)
                .order_by(LessonSegment.sequence_order)
            )
        )
        assessment = [item for item in lesson.assessment or [] if isinstance(item, dict)]

    usable = [s for s in segments if "safety_hold" not in (s.review_reasons or [])]
    if not usable:
        return {"helped": 0, "checks": 0}
    batches = [usable[i : i + PARTS_PER_CALL] for i in range(0, len(usable), PARTS_PER_CALL)]
    # After-lesson questions ride with the first call that has room for them.
    final_help = [item for item in assessment if not item.get("transferKind") and _lacks_help(item)]
    new_budget = [MAX_NEW_CHECKS if new_checks else 0]
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(batch: list[Any], with_final: bool) -> dict[str, Any]:
        async with limit:
            try:
                return await _write(
                    gateway, lesson, batch, final_help if with_final else [], new_budget, actor_id
                )
            except Exception as error:  # optional: never the lesson's failure
                logger.warning("Check help skipped lesson=%s: %s", lesson_id, type(error).__name__)
                return {}

    results = await asyncio.gather(*(one(batch, index == 0) for index, batch in enumerate(batches)))
    merged: dict[str, Any] = {"help": {}, "checks": {}}
    for result in results:
        merged["help"].update(result.get("help", {}))
        merged["checks"].update(result.get("checks", {}))
    if not merged["help"] and not merged["checks"]:
        return {"helped": 0, "checks": 0}
    return await _store(sessions, lesson_id, merged)


async def _signed_off(session: AsyncSession, lesson: Any) -> bool:
    from nevo.lesson_review import repositories

    if lesson.school_id is None:
        return False
    return (
        await repositories.latest_signoff(session, lesson.id, "checks", only_active=True)
        is not None
    )


async def _write(
    gateway: Any,
    lesson: Any,
    batch: list[Any],
    final_help: list[dict[str, Any]],
    new_budget: list[int],
    actor_id: UUID,
) -> dict[str, Any]:
    from nevo.content_parsing.depth import _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService
    from nevo.lesson_review.service import _lesson_safety_context

    help_work: dict[str, dict[str, Any]] = {}
    new_work: dict[str, Any] = {}
    for segment in batch:
        for check in segment.comprehension_checkpoints or []:
            if isinstance(check, dict) and check.get("id") and _lacks_help(check):
                help_work[f"{segment.id}:{check['id']}"] = check
        if (
            not segment.comprehension_checkpoints
            and segment.content_type in NEEDS_A_CHECK
            and len(segment.body.split()) >= MIN_WORDS
            and new_budget[0] > 0
        ):
            new_budget[0] -= 1
            new_work[str(segment.id)] = segment
    for item in final_help:
        if item.get("id"):
            help_work[f"assessment:{item['id']}"] = item
    if not help_work and not new_work:
        return {}

    work = {
        "help": [
            {
                "helpId": help_id,
                "prompt": check.get("prompt"),
                "options": check.get("options") or [],
                "answerKey": check.get("answerKey"),
            }
            for help_id, check in help_work.items()
        ],
        "newChecks": [{"segmentId": segment_id} for segment_id in new_work],
    }
    source = "\n\n".join(
        f"[segmentId {segment.id}] {segment.title or ''}\n{segment.body}" for segment in batch
    )[:24_000]
    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=actor_id,
            lesson_safety_context=_lesson_safety_context(
                lesson, batch[0], review_status="generation_pending_review"
            ),
            service=AiService.LESSON_GENERATION,
            prompt_name=PROMPT_NAME,
            variables={"source_text": source, "questions": json.dumps(work, ensure_ascii=False)},
            max_output_tokens=8192,
            timeout_seconds=120,
            json_output=True,
        )
    )
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise ValueError("Check help generation unavailable")
    payload: dict[str, Any] = _json_payload(result.text)
    written: dict[str, Any] = {"help": {}, "checks": {}}
    for row in payload.get("help") or []:
        help_id = str(row.get("helpId") or "") if isinstance(row, dict) else ""
        if help_id in help_work and (cleaned := clean_help(row, help_work[help_id])):
            written["help"][help_id] = cleaned
    for row in payload.get("checks") or []:
        segment_id = str(row.get("segmentId") or "") if isinstance(row, dict) else ""
        if segment_id in new_work and (check := clean_check(row, new_work[segment_id])):
            written["checks"][segment_id] = check
    return written


async def _store(
    sessions: async_sessionmaker[AsyncSession], lesson_id: UUID, merged: dict[str, Any]
) -> dict[str, int]:
    from nevo.db.models.content import Lesson, LessonSegment

    helped = added = 0
    async with sessions.begin() as session:
        lesson = await session.get(Lesson, lesson_id, with_for_update=True)
        if lesson is None or await _signed_off(session, lesson):
            # A teacher signed the checks off while this was written.
            return {"helped": 0, "checks": 0}
        segments = list(
            await session.scalars(
                select(LessonSegment).where(LessonSegment.lesson_id == lesson_id).with_for_update()
            )
        )
        for segment in segments:
            checks = [dict(check) for check in segment.comprehension_checkpoints or []]
            changed = False
            for check in checks:
                help_ = merged["help"].get(f"{segment.id}:{check.get('id')}")
                if help_ and _lacks_help(check):
                    check.update(help_)
                    changed = True
                    helped += 1
            new = merged["checks"].get(str(segment.id))
            if new and not checks:
                checks.append(new)
                segment.estimated_minutes = (segment.estimated_minutes or 0) + 1
                changed = True
                added += 1
            if changed:
                segment.comprehension_checkpoints = checks
        assessment = [
            dict(item) if isinstance(item, dict) else item for item in lesson.assessment or []
        ]
        assessment_changed = False
        for item in assessment:
            if not isinstance(item, dict):
                continue
            help_ = merged["help"].get(f"assessment:{item.get('id')}")
            if help_ and _lacks_help(item):
                item.update(help_)
                assessment_changed = True
                helped += 1
        if assessment_changed:
            lesson.assessment = assessment
    logger.info("Check help lesson=%s helped=%s checks=%s", lesson_id, helped, added)
    return {"helped": helped, "checks": added}
