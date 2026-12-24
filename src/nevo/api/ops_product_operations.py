"""Operational evidence with explicit accounting and capture boundaries."""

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
from nevo.ops.dashboard.product_operations import render, term_report
from nevo.ops.dashboard.shell import Period
from nevo.ops.economics_report import build_economics_report
from nevo.ops.operational_health_report import build_operational_health_report
from nevo.ops.pipeline_accounts_report import build_pipeline_accounts_report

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
            pipeline = await build_pipeline_accounts_report(session, **options)
            economics = await build_economics_report(session, **options)
            health = await build_operational_health_report(session, **options)
    except ValueError as error:
        if str(error) != "report_row_limit_exceeded":
            raise
        raise HTTPException(
            422,
            detail={
                "code": "product_operations_report_too_large",
                "message": "Choose a shorter period or a school/class filter.",
            },
        ) from error
    except (TimeoutError, SQLAlchemyError) as error:
        raise HTTPException(
            503, detail={"code": "product_operations_evidence_unavailable"}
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
        "pipelineAccounts": pipeline,
        "economics": economics,
        "operationalHealth": health,
        "interpretation": [
            "Current queue, account and job snapshots are separate from period activity.",
            "Readiness, provider acceptance and guardian inbox delivery are different boundaries.",
            "Media estimates and gateway estimates are separate accounting "
            "surfaces, not a combined bill.",
            "Retries and polls are observations, not proof of additional billable charges.",
            "An exact credit balance or exhaustion forecast requires a "
            "verified opening balance and top-ups.",
            "API requests do not establish screen views; missing navigation "
            "evidence stays unavailable.",
            "Missing and privacy-withheld evidence is never filled with zero.",
        ],
    }


@router.get("/api/ops/product-operations")
async def operations_json(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> dict[str, Any]:
    return await build_report(session, period, route, school_id, class_id)


@router.get("/api/ops/media-usage/view/product-operations", response_class=HTMLResponse)
async def operations_html(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    return html(render(await build_report(session, period, route, school_id, class_id), period))


@router.get("/api/ops/product-operations/report.md")
async def operations_report(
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
            "Content-Disposition": 'attachment; filename="nevo-product-operations.md"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Authorization, X-Nevo-Ops-Key",
        },
    )
