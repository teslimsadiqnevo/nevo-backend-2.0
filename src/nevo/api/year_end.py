"""S145: the whole-school year-end move (D12b).

The server proposes where each class goes (its year group's next year, the
same section where it can tell), the admin changes any row, and one commit
moves everyone, each as an ordinary move. Undo is open for 7 days.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.class_moves import YearEndRun
from nevo.domain.accounts.vocabulary import UserRole
from nevo.student_roster import class_moves

router = APIRouter(prefix="/api/v1", tags=["school administration"])

ADMINS = {UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN}


class ClassChoice(CamelResponse):
    class_id: UUID
    class_name: str


class YearEndPlanRow(CamelResponse):
    from_class_id: UUID
    from_class_name: str
    year_group: str | None
    #: Active pupils in the class now.
    pupils: int
    #: move: toClassId is the proposal. finishing: the final year (SS 3).
    #: needs_decision: see reason, and candidates where there are several.
    proposal: Literal["move", "finishing", "needs_decision"]
    to_class_id: UUID | None = None
    to_class_name: str | None = None
    reason: Literal["unknown_year_group", "no_next_class", "several_next_classes"] | None = None
    candidates: list[ClassChoice] = Field(default_factory=list)


class YearEndPlanResponse(CamelResponse):
    academic_session: str
    next_academic_session: str
    rows: list[YearEndPlanRow]


class YearEndRow(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_class_id: UUID = Field(alias="fromClassId")
    #: Null only with finishing true.
    to_class_id: UUID | None = Field(default=None, alias="toClassId")
    finishing: bool = False


class YearEndCommit(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    #: Only the classes listed move; a class left out stays as it is.
    rows: list[YearEndRow] = Field(min_length=1, max_length=500)
    #: Pupils held back: they stay in their class.
    held_back_student_ids: list[UUID] = Field(default_factory=list, alias="heldBackStudentIds")


class YearEndMove(CamelResponse):
    student_id: UUID
    from_class_id: UUID
    to_class_id: UUID | None
    finishing: bool


class YearEndRunResponse(CamelResponse):
    id: UUID
    committed_at: datetime
    committed_by_user_id: UUID | None
    undo_until: datetime
    undone_at: datetime | None
    can_undo: bool
    moved: int
    finished: int
    moves: list[YearEndMove]


class YearEndUndoResponse(YearEndRunResponse):
    #: Pupils put back, and pupils left alone because they had been moved or
    #: removed again since the run.
    undone_count: int
    skipped_count: int


def _run(run: YearEndRun) -> dict[str, object]:
    from datetime import UTC

    moves = [YearEndMove.model_validate(item) for item in run.moves]
    return {
        "id": run.id,
        "committed_at": run.committed_at,
        "committed_by_user_id": run.committed_by_user_id,
        "undo_until": run.undo_until,
        "undone_at": run.undone_at,
        "can_undo": run.undone_at is None and datetime.now(UTC) <= run.undo_until,
        "moved": sum(1 for move in moves if not move.finishing),
        "finished": sum(1 for move in moves if move.finishing),
        "moves": moves,
    }


def _refused(error: class_moves.YearEndConflict) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": error.code, "message": error.message})


@router.get("/year-end/plan", response_model=YearEndPlanResponse)
async def year_end_plan(
    principal: PrincipalDependency, session: DatabaseSession
) -> YearEndPlanResponse:
    """The proposal, row by row. Nothing moves until POST /year-end/runs."""

    actor = await require_school_actor(session, principal, roles=ADMINS)
    if actor.school_id is None:
        raise HTTPException(status_code=403, detail="School administrator required")
    current, upcoming, rows = await class_moves.year_end_plan(session, actor.school_id)
    return YearEndPlanResponse(
        academic_session=current,
        next_academic_session=upcoming,
        rows=[
            YearEndPlanRow(
                from_class_id=row.from_class_id,
                from_class_name=row.from_class_name,
                year_group=row.year_group,
                pupils=row.pupils,
                proposal=row.proposal,  # type: ignore[arg-type]
                to_class_id=row.to_class_id,
                to_class_name=row.to_class_name,
                reason=row.reason,  # type: ignore[arg-type]
                candidates=[ClassChoice.model_validate(item) for item in row.candidates],
            )
            for row in rows
        ],
    )


@router.post(
    "/year-end/runs",
    response_model=YearEndRunResponse,
    status_code=201,
    responses={
        409: {
            "description": "class_listed_twice, class_not_found or "
            "choose_a_class_or_finishing: the rows don't make one plan."
        }
    },
)
async def commit_year_end(
    payload: YearEndCommit, principal: PrincipalDependency, session: DatabaseSession
) -> dict[str, object]:
    """One commit for the whole school. Finishing pupils leave their class and
    their account is deactivated; Undo restores them within 7 days."""

    actor = await require_school_actor(session, principal, roles=ADMINS)
    if actor.school_id is None:
        raise HTTPException(status_code=403, detail="School administrator required")
    try:
        run = await class_moves.commit_year_end(
            session,
            school_id=actor.school_id,
            actor_user_id=actor.id,
            rows=[(row.from_class_id, row.to_class_id, row.finishing) for row in payload.rows],
            held_back=set(payload.held_back_student_ids),
        )
    except class_moves.YearEndConflict as error:
        await session.rollback()
        raise _refused(error) from error
    await session.commit()
    return _run(run)


@router.get("/year-end/runs/latest", response_model=YearEndRunResponse)
async def latest_year_end_run(
    principal: PrincipalDependency, session: DatabaseSession
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles=ADMINS)
    run = await session.scalar(
        select(YearEndRun)
        .where(YearEndRun.school_id == actor.school_id)
        .order_by(YearEndRun.committed_at.desc())
        .limit(1)
    )
    if run is None:
        raise HTTPException(
            status_code=404, detail={"code": "no_year_end_run", "message": "No year-end move yet."}
        )
    return _run(run)


@router.post(
    "/year-end/runs/{run_id}/undo",
    response_model=YearEndUndoResponse,
    responses={409: {"description": "already_undone or undo_window_passed"}},
)
async def undo_year_end(
    run_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> dict[str, object]:
    actor = await require_school_actor(session, principal, roles=ADMINS)
    run = await session.get(YearEndRun, run_id, with_for_update=True)
    if run is None or run.school_id != actor.school_id:
        raise HTTPException(status_code=404, detail="Year-end move not found")
    try:
        undone, skipped = await class_moves.undo_year_end(session, run, actor_user_id=actor.id)
    except class_moves.YearEndConflict as error:
        raise _refused(error) from error
    await session.commit()
    return {**_run(run), "undone_count": undone, "skipped_count": skipped}
