"""The decision trace: what the engine decided and on what (harness spec 2).

Four decision points write here:

lesson_start     next_work, when a learner opens a lesson: the concept, new
                 work or a return, the level it pitched at, the prerequisites
                 it judged met, the concepts it held back and why.
lesson_prepared  the parser, when a lesson is stored: the mechanism chosen
                 for each block of steps (co-construction or not).
adaptation       a mid-lesson adjustment: the action and its evidence.
check            a /me learner's answer marked: the verdict, the concept and
                 level it counts toward, and the mechanism of the block it
                 sits in, so entering and leaving a co-construction block
                 inside one lesson shows as consecutive checks.

Each names the signals it used and the ones it had none for. A learner with
no mastery data at all (every learner in January) shows up as a decision
made with ``concept_mastery`` and ``level_mastery`` missing, which is the
thing a test needs to see.

Internal. Nothing here is served to a learner, a teacher or a school.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.decision_trace import DecisionTrace

CO_CONSTRUCTION = "co_construction"


def record(
    session: AsyncSession,
    kind: str,
    *,
    decided: dict[str, object],
    used: Iterable[str] = (),
    missing: Iterable[str] = (),
    learner_id: UUID | None = None,
    lesson_id: UUID | None = None,
) -> DecisionTrace:
    row = DecisionTrace(
        kind=kind,
        learner_id=learner_id,
        lesson_id=lesson_id,
        decided=dict(_jsonable(decided)),
        signals_used=sorted(set(used)),
        signals_missing=sorted(set(missing)),
    )
    session.add(row)
    return row


def signals(**present: bool) -> tuple[list[str], list[str]]:
    """Split named signals into (used, missing) by whether there was data."""

    return (
        [name for name, has in present.items() if has],
        [name for name, has in present.items() if not has],
    )


def block_mechanism(calculation: object, interactive: object) -> str:
    """The one rule for which mechanism teaches a block (S120).

    The lesson read, the offline package and the decision log all call this,
    so the child's screen and the engine's record cannot disagree.

    Co-construction is a calculation variant of type co_construction, as a
    stored dict or a validated model; a calculation that lost its variant
    falls back to text (service.validated_delivery). Then interactive, for an
    activity variant that is present and not empty. Otherwise explanation.
    """

    # A stored variant written before "type" existed is a co-construction:
    # that is the model's default, and what the player has always shown it as.
    if isinstance(calculation, dict):
        kind = calculation.get("type", CO_CONSTRUCTION) if calculation else None
    else:
        kind = getattr(calculation, "type", None)
    if kind == CO_CONSTRUCTION:
        return CO_CONSTRUCTION
    if interactive is not None and interactive != {} and interactive != []:
        return "interactive"
    return "explanation"


def mechanism(segment: object) -> str:
    """The mechanism a stored block was given (block_mechanism)."""

    return block_mechanism(
        getattr(segment, "calculation_variant", None),
        getattr(segment, "interactive_variant", None),
    )


def lesson_prepared(
    session: AsyncSession,
    *,
    lesson_id: UUID,
    uploaded_by: UUID,
    segments: Iterable[Any],
    subject: object,
) -> None:
    blocks = [
        {"segmentKey": segment.segment_key, "mechanism": mechanism(segment)} for segment in segments
    ]
    share = (
        sum(1 for block in blocks if block["mechanism"] == CO_CONSTRUCTION) / len(blocks)
        if blocks
        else 0.0
    )
    used, missing = signals(subject=bool(subject))
    record(
        session,
        "lesson_prepared",
        learner_id=uploaded_by,
        lesson_id=lesson_id,
        decided={"blocks": blocks, "coConstructionShare": round(share, 3)},
        used=used,
        missing=missing,
    )


def check(
    session: AsyncSession,
    *,
    learner_id: UUID,
    lesson_id: UUID,
    attempt: object,
    question: dict[str, Any],
    segment: object | None,
) -> DecisionTrace:
    """The verdict on one answer and what it was decided on."""

    concept = question.get("conceptId")
    level = question.get("masteryLevel")
    response_ms = getattr(attempt, "response_time_ms", None)
    used, missing = signals(
        answer_key=question.get("answerKey") is not None,
        concept=bool(concept),
        level=bool(level),
        response_time=response_ms is not None,
    )
    return record(
        session,
        "check",
        decided={
            "questionId": getattr(attempt, "question_id", None),
            "correct": getattr(attempt, "correct", None),
            "attemptNumber": getattr(attempt, "attempt_number", None),
            "source": getattr(attempt, "source", None),
            "conceptId": concept,
            "level": level,
            "mechanism": mechanism(segment) if segment is not None else None,
            "blockOrder": getattr(segment, "sequence_order", None),
            "offlineMarked": getattr(attempt, "offline_marked", False),
        },
        used=used,
        missing=missing,
        learner_id=learner_id,
        lesson_id=lesson_id,
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    return value
