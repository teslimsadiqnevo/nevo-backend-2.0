"""Earlier ideas for a /me learner's own lesson (ME-K22, Lydia 10 Dec).

In a school, a teacher links an idea to the ideas it builds on
(PUT /concepts/{id}/curriculum), and the engine holds a child back until
those are met. A /me learner has no teacher, and every concept belongs to
the lesson it came from, so nothing was ever linked and nothing was held
back. Lydia ruled that holding back exists on /me too, starting by itself
once a learner has history in a subject.

So, as a /me lesson is prepared: if the learner has earlier lessons in the
same subject, the model is shown the new lesson's ideas and the earlier
ones, and picks, for each new idea, at most two earlier ideas it directly
builds on. When it is unsure it links nothing: a wrong link keeps a learner
out of a lesson they uploaded themselves, which is worse than a missed one.
Links only ever point from the new lesson back to earlier ones, so they
cannot form a cycle.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

PROMPT_NAME = "concept_prerequisites.default"

#: At most this many earlier ideas a new one waits on.
MAX_LINKS = 2

#: The learner's most recent earlier ideas in the subject shown to the model.
MAX_EARLIER = 40

#: Words of a section shown to say what an idea is about.
SUMMARY_CHARACTERS = 400


async def link_earlier_ideas(
    sessions: async_sessionmaker[AsyncSession], gateway: Any, lesson_id: UUID, actor_id: UUID
) -> int:
    """Link a /me lesson's ideas to the learner's earlier ones; how many were linked."""

    from nevo.content_parsing.concept_names import readable_concept_name
    from nevo.db.models.content import Lesson, LessonSegment
    from nevo.db.models.frontend_support import Concept

    async with sessions() as session:
        lesson = await session.get(Lesson, lesson_id)
        if lesson is None or lesson.school_id is not None:
            return 0  # a school's ideas are linked by its teachers
        new = list(await session.scalars(select(Concept).where(Concept.lesson_id == lesson.id)))
        subject = next((item.subject for item in new if item.subject), None) or lesson.subject
        if not new or not subject:
            return 0  # no subject, no history to read it against
        earlier = list(
            await session.scalars(
                select(Concept)
                .join(Lesson, Lesson.id == Concept.lesson_id)
                .where(
                    Lesson.created_by_user_id == lesson.created_by_user_id,
                    Lesson.school_id.is_(None),
                    Lesson.id != lesson.id,
                    Lesson.created_at < lesson.created_at,
                    func.lower(Concept.subject) == subject.casefold(),
                )
                .order_by(Lesson.created_at.desc())
                .limit(MAX_EARLIER)
            )
        )
        if not earlier:
            return 0
        bodies = {
            concept_id: body
            for concept_id, body in (
                await session.execute(
                    select(LessonSegment.concept_id, LessonSegment.body)
                    .where(LessonSegment.lesson_id == lesson.id)
                    .order_by(LessonSegment.sequence_order)
                )
            ).all()
            if concept_id is not None
        }
        anchor = await session.scalar(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson.id)
            .order_by(LessonSegment.sequence_order)
            .limit(1)
        )
    if anchor is None:
        return 0

    new_ideas = [
        {
            "id": str(item.id),
            "name": readable_concept_name(item.name),
            "about": " ".join(str(bodies.get(item.id) or "").split())[:SUMMARY_CHARACTERS],
        }
        for item in new
    ]
    earlier_ideas = [
        {"id": str(item.id), "name": readable_concept_name(item.name)} for item in earlier
    ]
    links = await _ask(gateway, lesson, anchor, actor_id, new_ideas, earlier_ideas)
    if not links:
        return 0
    async with sessions.begin() as session:
        for concept_id, prerequisites in links.items():
            concept = await session.get(Concept, concept_id)
            if concept is not None:
                concept.prerequisite_ids = prerequisites
    return len(links)


async def _ask(
    gateway: Any,
    lesson: Any,
    anchor: Any,
    actor_id: UUID,
    new_ideas: list[dict[str, str]],
    earlier_ideas: list[dict[str, str]],
) -> dict[UUID, list[str]]:
    from nevo.content_parsing.depth import _json_payload
    from nevo.domain.ai_gateway.entities import AiGenerationRequest
    from nevo.domain.ai_gateway.vocabulary import AiService
    from nevo.lesson_review.service import _lesson_safety_context

    result = await gateway.generate(
        AiGenerationRequest(
            requester_user_id=actor_id,
            lesson_safety_context=_lesson_safety_context(
                lesson, anchor, review_status="generation_pending_review"
            ),
            service=AiService.LESSON_GENERATION,
            prompt_name=PROMPT_NAME,
            variables={
                "new_ideas": json.dumps(new_ideas, ensure_ascii=False),
                "earlier_ideas": json.dumps(earlier_ideas, ensure_ascii=False),
            },
            max_output_tokens=2048,
            timeout_seconds=60,
            json_output=True,
        )
    )
    if result.fallback_used or result.stop_reason == "max_tokens":
        raise ValueError("Earlier ideas unavailable")
    return clean_links(_json_payload(result.text), new_ideas, earlier_ideas)


def clean_links(
    payload: dict[str, Any], new_ideas: list[dict[str, str]], earlier_ideas: list[dict[str, str]]
) -> dict[UUID, list[str]]:
    """Only ids that were offered, earlier ones only, two at most, no repeats."""

    new_ids = {item["id"] for item in new_ideas}
    earlier_ids = {item["id"] for item in earlier_ideas}
    links: dict[UUID, list[str]] = {}
    for row in payload.get("links") or []:
        if not isinstance(row, dict) or str(row.get("ideaId")) not in new_ids:
            continue
        chosen = [str(value) for value in row.get("earlierIds") or [] if str(value) in earlier_ids]
        chosen = list(dict.fromkeys(chosen))[:MAX_LINKS]
        if chosen:
            links[UUID(str(row["ideaId"]))] = chosen
    return links
