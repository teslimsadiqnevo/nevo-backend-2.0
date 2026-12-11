"""Real-world application questions, written for every concept as a lesson is prepared.

11 Dec. The four-part transfer set (two applications in different contexts,
a comparison and a judgement, S40/C25) existed only when a teacher pressed
Generate on the review screen: twelve answers in the system against five
hundred ordinary checks, and none at all on /me, where there is no teacher.
The content was the gap, not the features.

So the upload worker now writes a set for each concept before the lesson is
marked ready, with the same prompt, the same checks and the same storage as
the teacher's button (lesson_review.service.transfer_question and
check_transfer_set). What happens next is the lesson's ordinary review:

- On /me the lesson stands signed off by its own learner
  (api.lesson_review._signed_off_by_its_own_learner), so the set reaches the
  learner like every other check, after the safety checker has passed it.
- In a school the set is pending until a teacher approves it as a set, as
  it always was; now it is waiting on the review screen instead of needing
  to be asked for.

Optional by construction, like pictures: a concept whose set fails (the
model is unavailable, the output does not pair, the safety check refuses)
is skipped and logged, and the lesson is never held back or failed for it.
A set is never written over one that exists, and never into a school lesson
whose checks a teacher has already signed off, because adding to the checks
would lapse that sign-off.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

#: A lesson's concepts that get a set, at most. One model call each, so this
#: bounds what one upload can cost; a long textbook chapter keeps the first.
MAX_CONCEPTS = 8
#: Concepts written at once.
CONCURRENCY = 2
#: The source handed to the model, as the teacher's button hands it.
SOURCE_LIMIT = 12_000


async def add_transfer_sets(
    sessions: async_sessionmaker[AsyncSession], gateway: Any, lesson_id: UUID, actor_id: UUID
) -> int:
    """Write a set for each concept that has none; return how many sets were added."""

    from nevo.lesson_review import repositories

    async with sessions() as session:
        lesson = await repositories.get_lesson(session, lesson_id)
        if lesson is None:
            return 0
        segments = await repositories.list_segments(session, lesson_id)
        has_set = {
            str(item.get("conceptId"))
            for item in lesson.assessment or []
            if isinstance(item, dict) and item.get("transferKind")
        }
        by_concept: dict[UUID, list[Any]] = defaultdict(list)
        for segment in segments:
            if segment.concept_id is None or "safety_hold" in (segment.review_reasons or []):
                continue
            by_concept[segment.concept_id].append(segment)
        work = []
        for concept_id, parts in list(by_concept.items())[:MAX_CONCEPTS]:
            if str(concept_id) in has_set:
                continue
            concept = await repositories.get_concept(session, concept_id)
            if concept is not None:
                work.append((concept, parts))
        if not work:
            return 0

    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(concept: Any, parts: list[Any]) -> tuple[UUID, list[dict[str, Any]] | None]:
        async with limit:
            try:
                return concept.id, await _generate(gateway, lesson, concept, parts, actor_id)
            except Exception as error:  # optional: never the lesson's failure
                logger.warning(
                    "Transfer set skipped lesson=%s concept=%s: %s",
                    lesson_id,
                    concept.id,
                    type(error).__name__,
                )
                return concept.id, None

    results = await asyncio.gather(*(one(concept, parts) for concept, parts in work))
    sets = [(concept_id, questions) for concept_id, questions in results if questions]
    if not sets:
        return 0
    return await _store(sessions, lesson_id, sets)


async def _generate(
    gateway: Any, lesson: Any, concept: Any, parts: list[Any], actor_id: UUID
) -> list[dict[str, Any]]:
    from nevo.content_parsing.concept_names import readable_concept_name
    from nevo.content_parsing.depth import _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService
    from nevo.lesson_review.service import (
        _lesson_safety_context,
        check_transfer_set,
        transfer_question,
    )

    concept_name = readable_concept_name(concept.name)
    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=actor_id,
            lesson_safety_context=_lesson_safety_context(
                lesson, parts[0], review_status="generation_pending_review"
            ),
            service=AiService.LESSON_GENERATION,
            prompt_name="content_transfer.default",
            variables={
                "concept_name": concept_name,
                "source_text": "\n\n".join(part.body for part in parts)[:SOURCE_LIMIT],
            },
            max_output_tokens=4096,
            timeout_seconds=90,
            json_output=True,
        )
    )
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise ValueError("Transfer generation unavailable")
    rows = _json_payload(result.text)["items"]
    kinds = {"application_a", "application_b", "comparison", "judgement"}
    if (
        not isinstance(rows, list)
        or len(rows) != 4
        or {row.get("kind") for row in rows if isinstance(row, dict)} != kinds
    ):
        raise ValueError("Expected four distinct transfer kinds")
    questions = [
        transfer_question(row, lesson.id, concept, concept_name, parts[0].id) for row in rows
    ]
    check_transfer_set(questions)
    return questions


async def _store(
    sessions: async_sessionmaker[AsyncSession],
    lesson_id: UUID,
    sets: list[tuple[UUID, list[dict[str, Any]]]],
) -> int:
    from nevo.lesson_review import repositories

    async with sessions.begin() as session:
        lesson = await repositories.get_lesson(session, lesson_id, for_update=True)
        if lesson is None:
            return 0
        if lesson.school_id is not None and await repositories.latest_signoff(
            session, lesson_id, "checks", only_active=True
        ):
            # A teacher signed the checks off while the sets were written;
            # adding to the checks now would lapse that. The button on the
            # review screen is still there.
            return 0
        present = {
            str(item.get("conceptId"))
            for item in lesson.assessment or []
            if isinstance(item, dict) and item.get("transferKind")
        }
        fresh = [questions for concept_id, questions in sets if str(concept_id) not in present]
        lesson.assessment = [*(lesson.assessment or []), *(q for group in fresh for q in group)]
    return len(fresh)
