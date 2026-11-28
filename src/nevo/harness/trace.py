"""The decision trace: what the engine decided and on what (harness spec 2).

Three decision points write here:

lesson_start     next_work, when a learner opens a lesson: the concept, new
                 work or a return, the level it pitched at, the prerequisites
                 it judged met, the concepts it held back and why.
lesson_prepared  the parser, when a lesson is stored: the mechanism chosen
                 for each block of steps (co-construction or not).
adaptation       a mid-lesson adjustment: the action and its evidence.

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


def mechanism(segment: object) -> str:
    """The mechanism a stored block was given.

    Co-construction is a calculation that kept its worked variant; a
    calculation that lost it falls back to text (service.validated_delivery).
    Otherwise the block is taught through the modalities it kept.
    """

    variant = getattr(segment, "calculation_variant", None)
    if isinstance(variant, dict) and variant.get("type") == CO_CONSTRUCTION:
        return CO_CONSTRUCTION
    if getattr(segment, "interactive_variant", None):
        return "interactive"
    return "explanation"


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


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    return value
