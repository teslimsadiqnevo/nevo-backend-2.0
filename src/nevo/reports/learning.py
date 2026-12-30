"""The four learning reports (D09b, S94): never a child, never a score.

Everything comes from the ledger of marked answers, which says where a learner
stood on a concept at each of the three levels before and after each answer.
A concept is secure once a level of it is reached.

Baseline and endline are the same learner-and-concept pairs read at two
moments, so a new topic cannot look like progress or the lack of it.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.mastery_evidence import MasteryTransitionEvidence as Ledger
from nevo.db.models.review_evidence import ConceptReviewEvidence
from nevo.transformation_metrics.service import REPORTING_FLOOR

#: available, withheld (too few learners for a figure to describe a group), or
#: no_evidence (nothing recorded yet: the report's empty state).
State = Literal["available", "withheld", "no_evidence"]
Pair = tuple[UUID, UUID]
LEVELS = ("knowledge", "application", "analysis")


@dataclass(frozen=True, slots=True)
class Finding:
    """Whole percentages by name, only where the state is available."""

    state: State
    percent: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LearningReports:
    baseline: Finding
    depth: Finding
    retention: Finding
    furthest_behind: Finding


def _percent(part: float, whole: float) -> int:
    return round(100 * part / whole)


def _gate(learners: int) -> State | None:
    """Why there is no figure to give, or None when there is one."""

    if not learners:
        return "no_evidence"
    return "withheld" if learners < REPORTING_FLOOR else None


async def _states(
    session: AsyncSession, learners: list[UUID], since: datetime | None, until: datetime
) -> tuple[dict[Pair, dict[str, bool]], dict[Pair, dict[str, bool]]]:
    """Whether each level of each pair was reached: at the start, and by the end."""

    key = (Ledger.student_id, Ledger.concept_id, Ledger.mastery_level)
    before = Ledger.level_before["state"].astext
    after = Ledger.level_after["state"].astext

    def rows(end: datetime, *, newest: bool) -> Select[Any]:
        order = (
            (Ledger.occurred_at.desc(), Ledger.id.desc())
            if newest
            else (Ledger.occurred_at, Ledger.id)
        )
        return (
            select(*key, before, after)
            .distinct(*key)
            .where(
                Ledger.student_id.in_(learners),
                Ledger.synthetic.is_(False),
                Ledger.level_status == "collected",
                Ledger.mastery_level.in_(LEVELS),
                Ledger.occurred_at < end,
            )
            .order_by(*key, *order)
        )

    start: dict[Pair, dict[str, bool]] = defaultdict(dict)
    end: dict[Pair, dict[str, bool]] = defaultdict(dict)
    for student, concept, level, held, reached in await session.execute(rows(until, newest=False)):
        # Nothing held before the first answer: that answer is the start.
        start[student, concept][level] = (held or reached) == "reached"
    if since is not None:
        for student, concept, level, _, reached in await session.execute(rows(since, newest=True)):
            start[student, concept][level] = reached == "reached"
    for student, concept, level, _, reached in await session.execute(rows(until, newest=True)):
        end[student, concept][level] = reached == "reached"
    return start, end


def _baseline(start: dict[Pair, dict[str, bool]], end: dict[Pair, dict[str, bool]]) -> Finding:
    refused = _gate(len({student for student, _ in end}))
    if refused:
        return Finding(refused)
    return Finding(
        "available",
        {
            "secure_at_start": _percent(sum(any(start[p].values()) for p in end), len(end)),
            "secure_now": _percent(sum(any(end[p].values()) for p in end), len(end)),
        },
    )


def _depth(end: dict[Pair, dict[str, bool]]) -> Finding:
    refused = _gate(len({student for student, _ in end}))
    if refused:
        return Finding(refused)
    return Finding(
        "available",
        {
            level: _percent(sum(held.get(level, False) for held in end.values()), len(end))
            for level in LEVELS
        },
    )


def _furthest_behind(
    start: dict[Pair, dict[str, bool]], end: dict[Pair, dict[str, bool]]
) -> Finding:
    """The gap between the quarter who started with least secure and the rest.

    Both shares, and the points between them as rounded, so that what a head
    reads adds up (S214): the gap is never shown on its own. Who is
    in the quarter is settled at the start and does not change after. Both
    sides have to be big enough to report.
    """

    pairs: dict[UUID, list[Pair]] = defaultdict(list)
    for pair in end:
        pairs[pair[0]].append(pair)
    refused = _gate(len(pairs))
    if refused:
        return Finding(refused)

    def share(student: UUID, at: dict[Pair, dict[str, bool]]) -> float:
        return sum(any(at[p].values()) for p in pairs[student]) / len(pairs[student])

    ranked = sorted(pairs, key=lambda student: (share(student, start), str(student)))
    size = max(REPORTING_FLOOR, math.ceil(len(ranked) / 4))
    behind, rest = ranked[:size], ranked[size:]
    if len(rest) < REPORTING_FLOOR:
        return Finding("withheld")

    def secure(group: list[UUID], at: dict[Pair, dict[str, bool]]) -> int:
        return round(100 * sum(share(student, at) for student in group) / len(group))

    rest_start, rest_now = secure(rest, start), secure(rest, end)
    lowest_start, lowest_now = secure(behind, start), secure(behind, end)
    return Finding(
        "available",
        {
            "rest_secure_at_start": rest_start,
            "rest_secure_now": rest_now,
            "lowest_secure_at_start": lowest_start,
            "lowest_secure_now": lowest_now,
            "gap_at_start": rest_start - lowest_start,
            "gap_now": rest_now - lowest_now,
        },
    )


async def _retention(
    session: AsyncSession, learners: list[UUID], since: datetime | None, until: datetime
) -> Finding:
    """What happened when a concept came back after a gap.

    A concept's first review is where its spacing starts, not a return. Held
    is right first time, unaided; a hint or a second try is another look.
    """

    snapshot = ConceptReviewEvidence.schedule_snapshot
    query = select(
        func.count(ConceptReviewEvidence.id),
        func.count(ConceptReviewEvidence.id).filter(ConceptReviewEvidence.outcome == "first_time"),
        func.count(func.distinct(ConceptReviewEvidence.student_id)),
    ).where(
        ConceptReviewEvidence.student_id.in_(learners),
        ConceptReviewEvidence.recorded_at < until,
        ConceptReviewEvidence.outcome.in_(
            ["first_time", "after_hint", "second_attempt", "not_recalled"]
        ),
        snapshot["applied"].astext == "true",
        snapshot["reviewCount"].as_integer() > 1,
    )
    if since is not None:
        query = query.where(ConceptReviewEvidence.recorded_at >= since)
    returned, held, seen = (await session.execute(query)).one()
    refused = _gate(int(seen))
    if refused:
        return Finding(refused)
    share = _percent(held, returned)
    return Finding("available", {"held": share, "needed_another_look": 100 - share})


async def learning_reports(
    session: AsyncSession, learners: list[UUID], *, since: datetime | None, until: datetime
) -> LearningReports:
    start, end = await _states(session, learners, since, until)
    return LearningReports(
        baseline=_baseline(start, end),
        depth=_depth(end),
        retention=await _retention(session, learners, since, until),
        furthest_behind=_furthest_behind(start, end),
    )
