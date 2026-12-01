"""Boredom's step-up: a harder item, chosen by the engine. S46, L112 f.

The player decides when a child looks under-challenged and records that it
offered harder work (step_up_offered). What it offers is the engine's
choice, made here: an approved check on the same concept, at a level above
the highest the child has reached, from this part of the lesson or one
already behind them (never a later part, so nothing the child has not been
taught yet is used as a step-up), and not already passed in this sitting.

It is marked by the ordinary attempts route, as a checkpoint, so a miss
opens hints exactly as it does on any other check and a pass feeds the
level it was set at. A step-up does not move the child on: the lesson
carries on from where it was.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.content import LessonSegment
from nevo.db.models.mastery import StudentConceptLevelMastery
from nevo.db.models.product import LessonQuestionAttempt
from nevo.db.models.signal_event import LessonSession
from nevo.mastery.read import (
    _FROM_ENGINE,
    LEVELS,
    Level,
    highest_reached,
    level_state,
)

#: Where the delivered item is kept on the sitting, so the gate's
#: one-check-at-a-time rule lets this one through.
DELIVERY_KEY = "stepUp"


@dataclass(frozen=True)
class HarderItem:
    segment: LessonSegment
    question: dict[str, Any]
    level: Level


def _concept_of(segment: LessonSegment, question: dict[str, Any]) -> str | None:
    key = question.get("conceptId") or segment.concept_id
    return str(key) if key else None


async def harder_item(
    session: AsyncSession, sitting: LessonSession, segment: LessonSegment
) -> HarderItem | None:
    from nevo.api.lesson_review import approved_check_ids

    concepts = {
        key
        for key in [
            str(segment.concept_id) if segment.concept_id else None,
            *(_concept_of(segment, item) for item in segment.comprehension_checkpoints or []),
        ]
        if key
    }
    if not concepts:
        return None
    rows = list(
        await session.scalars(
            select(StudentConceptLevelMastery).where(
                StudentConceptLevelMastery.student_id == sitting.student_id,
                StudentConceptLevelMastery.concept_id.in_([UUID(key) for key in concepts]),
            )
        )
    )
    reached_by_concept: dict[str, Level | None] = {}
    for concept in concepts:
        states = {
            _FROM_ENGINE[row.mastery_level]: state
            for row in rows
            if str(row.concept_id) == concept
            and row.mastery_level in _FROM_ENGINE
            and (state := level_state(row)) is not None
        }
        reached_by_concept[concept] = highest_reached(states)
    approved = await approved_check_ids(session, sitting.lesson_id)
    passed = set(
        await session.scalars(
            select(LessonQuestionAttempt.question_id).where(
                LessonQuestionAttempt.session_id == sitting.id,
                LessonQuestionAttempt.correct.is_(True),
            )
        )
    )
    parts = list(
        await session.scalars(
            select(LessonSegment)
            .where(
                LessonSegment.lesson_id == sitting.lesson_id,
                LessonSegment.sequence_order <= segment.sequence_order,
            )
            .order_by(LessonSegment.sequence_order.desc())
        )
    )
    candidates: list[tuple[int, int, HarderItem]] = []
    for distance, part in enumerate(parts):
        if "safety_hold" in (part.review_reasons or []):
            continue
        for question in part.comprehension_checkpoints or []:
            question_id = str(question.get("id"))
            item_concept = _concept_of(part, question)
            level_name = question.get("masteryLevel")
            if (
                item_concept not in concepts
                or level_name not in _FROM_ENGINE
                or (str(part.id), question_id) not in approved
                or question_id in passed
            ):
                continue
            level = _FROM_ENGINE[str(level_name)]
            reached = reached_by_concept.get(str(item_concept))
            # Harder than the child has shown: above the highest level reached,
            # and above the first level when nothing is reached yet.
            floor = LEVELS.index(reached) if reached else 0
            if LEVELS.index(level) <= floor:
                continue
            candidates.append((LEVELS.index(level), distance, HarderItem(part, question, level)))
    if not candidates:
        return None
    return min(candidates, key=lambda item: (item[0], item[1]))[2]


def is_delivered(sitting: Any, segment: Any, question_id: str) -> bool:
    delivered = (sitting.delivery_state or {}).get(DELIVERY_KEY) or {}
    return delivered.get("questionId") == str(question_id) and delivered.get("segmentId") == str(
        segment.id
    )
