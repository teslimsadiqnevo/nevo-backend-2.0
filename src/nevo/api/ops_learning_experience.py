"""Aggregate explanations of learning; never a learner profile or diagnosis."""

import asyncio
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Any, TypedDict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from nevo.api.dependencies import DatabaseSession
from nevo.api.media_ops import ViewPeriod, html, ops_access
from nevo.api.ops_outcomes import Route
from nevo.ops.affect_scaffold_report import build_affect_scaffold_report
from nevo.ops.calibration_reading_report import build_calibration_reading_report
from nevo.ops.dashboard.learning_experience import render, term_report
from nevo.ops.dashboard.shell import Period
from nevo.ops.engagement_report import build_engagement_report

router = APIRouter(tags=["operations"], dependencies=[Depends(ops_access)])


class ReportOptions(TypedDict):
    since: datetime
    until: datetime
    route: Route
    school_id: UUID | None
    class_id: UUID | None


async def build_report(
    session: DatabaseSession,
    period: Period,
    route: Route,
    school_id: UUID | None,
    class_id: UUID | None,
) -> dict[str, Any]:
    if route == "individual" and (school_id is not None or class_id is not None):
        raise HTTPException(422, detail={"code": "individual_route_has_no_school_cohort"})
    since = datetime.combine(period.first, time.min, tzinfo=UTC)
    until = datetime.combine(period.last + timedelta(days=1), time.min, tzinfo=UTC)
    options: ReportOptions = {
        "since": since,
        "until": until,
        "route": route,
        "school_id": school_id,
        "class_id": class_id,
    }
    try:
        # Sequential on one session. A failed source is unavailable, never zero.
        async with asyncio.timeout(20):
            affect = await build_affect_scaffold_report(session, **options)
            calibration = await build_calibration_reading_report(session, **options)
            engagement = await build_engagement_report(session, **options)
    except ValueError as error:
        if str(error) != "report_row_limit_exceeded":
            raise
        raise HTTPException(
            422,
            detail={
                "code": "learning_experience_report_too_large",
                "message": "Choose a shorter period or a school/class filter.",
            },
        ) from error
    except (TimeoutError, SQLAlchemyError) as error:
        raise HTTPException(
            503, detail={"code": "learning_experience_evidence_unavailable"}
        ) from error
    return {
        "period": {
            "from": since.isoformat(),
            "untilExclusive": until.isoformat(),
            "timezone": "UTC",
        },
        "generatedAt": datetime.now(UTC).isoformat(),
        "filters": {
            "route": route,
            "schoolId": str(school_id) if school_id else None,
            "classId": str(class_id) if class_id else None,
        },
        "affectScaffolds": affect,
        "calibrationReading": calibration,
        "engagement": engagement,
        "interpretation": [
            "Current snapshots and observed-period histories are different measures.",
            "Future reporting dates do not establish elapsed follow-up or completed returns.",
            "Affect and reading estimates are engine inferences, not clinical diagnoses.",
            "Subsequent evidence is observational and does not establish causation.",
            "Calibration checks and sustained mastery use different definitions.",
            "Wall-clock durations and recorded client timing are not verified active study time.",
            "Missing and withheld evidence stays unavailable rather than being filled with zero.",
        ],
    }


@router.get("/api/ops/learning-experience")
async def experience_json(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> dict[str, Any]:
    return await build_report(session, period, route, school_id, class_id)


@router.get("/api/ops/media-usage/view/learning-experience", response_class=HTMLResponse)
async def experience_html(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    return html(render(await build_report(session, period, route, school_id, class_id), period))


@router.get("/api/ops/learning-experience/report.md")
async def experience_report(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> Response:
    return Response(
        term_report(await build_report(session, period, route, school_id, class_id)),
        media_type="text/markdown",
        headers={
            "Content-Disposition": 'attachment; filename="nevo-learning-experience.md"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Authorization, X-Nevo-Ops-Key",
        },
    )
