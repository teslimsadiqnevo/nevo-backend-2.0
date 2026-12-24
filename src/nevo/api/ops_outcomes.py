"""Private aggregate learning evidence; school result writes have their own staff API."""

import asyncio
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from nevo.api.dependencies import DatabaseSession
from nevo.api.media_ops import ViewPeriod, html, ops_access
from nevo.ops.dashboard.outcomes import render, term_report
from nevo.ops.dashboard.shell import Period
from nevo.ops.intervention_retention import build_intervention_retention_report
from nevo.ops.learning_outcomes import build_mastery_report

router = APIRouter(tags=["operations"], dependencies=[Depends(ops_access)])
Route = Literal["all", "individual", "school"]


async def build_report(
    session: DatabaseSession,
    period: Period,
    route: Route,
    school_id: UUID | None,
    class_id: UUID | None,
) -> dict[str, Any]:
    from nevo.school_results.service import build_school_results_report

    if route == "individual" and (school_id is not None or class_id is not None):
        raise HTTPException(422, detail={"code": "individual_route_has_no_school_cohort"})
    since = datetime.combine(period.first, time.min, tzinfo=UTC)
    until = datetime.combine(period.last + timedelta(days=1), time.min, tzinfo=UTC)
    try:
        # One session cannot execute concurrent statements. Bound the complete
        # report and query each source sequentially; never invent zeros on failure.
        async with asyncio.timeout(20):
            mastery = await build_mastery_report(
                session,
                since=since,
                until=until,
                route=route,
                school_id=school_id,
                class_id=class_id,
            )
            follow_up = await build_intervention_retention_report(
                session,
                since=since,
                until=until,
                route=route,
                school_id=school_id,
                class_id=class_id,
            )
            results = (
                await build_school_results_report(
                    session, since=since, until=until, school_id=school_id, class_id=class_id
                )
                if route != "individual"
                else {"status": "not_applicable", "assessments": []}
            )
    except TimeoutError as error:
        raise HTTPException(
            503, detail={"code": "outcomes_evidence_temporarily_unavailable"}
        ) from error
    except ValueError as error:
        if str(error) != "report_row_limit_exceeded":
            raise
        raise HTTPException(
            422,
            detail={
                "code": "outcomes_report_too_large",
                "message": "Choose a shorter period or a school/class filter.",
            },
        ) from error
    except SQLAlchemyError as error:
        raise HTTPException(
            503, detail={"code": "outcomes_evidence_temporarily_unavailable"}
        ) from error
    return {
        "period": {
            "from": since.isoformat(),
            "untilExclusive": until.isoformat(),
            "timezone": "UTC",
        },
        "filters": {
            "route": route,
            "schoolId": str(school_id) if school_id else None,
            "classId": str(class_id) if class_id else None,
        },
        "mastery": mastery,
        "followUp": follow_up,
        "schoolResults": results,
        "interpretation": [
            "Current mastery is a current snapshot. The selected period filters observed changes.",
            "Missing history and pending returns are different from zero or failure.",
            "Intervention follow-up is observational and does not establish causation.",
            "Small groups and complementary cells are withheld across the report and exports.",
        ],
    }


@router.get("/api/ops/learning-outcomes")
async def outcomes_json(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> dict[str, Any]:
    return await build_report(session, period, route, school_id, class_id)


@router.get("/api/ops/media-usage/view/learning-outcomes", response_class=HTMLResponse)
async def outcomes_html(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    return html(render(await build_report(session, period, route, school_id, class_id), period))


@router.get("/api/ops/learning-outcomes/report.md")
async def outcomes_report(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> Response:
    data = await build_report(session, period, route, school_id, class_id)
    return Response(
        term_report(data),
        media_type="text/markdown",
        headers={
            "Content-Disposition": 'attachment; filename="nevo-learning-outcomes.md"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Authorization, X-Nevo-Ops-Key",
        },
    )
