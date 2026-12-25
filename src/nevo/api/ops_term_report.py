"""One captured aggregate artifact spanning learning, operations, money and obligations."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response

from nevo.api.dependencies import DatabaseSession
from nevo.api.media_ops import ViewPeriod, html, ops_access
from nevo.api.ops_outcomes import Route
from nevo.ops.dashboard.overview import render as render_overview
from nevo.ops.dashboard.term_report import markdown_report, render
from nevo.ops.term_report import build_term_report

router = APIRouter(tags=["operations"], dependencies=[Depends(ops_access)])


async def capture(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route,
    school_id: UUID | None,
    class_id: UUID | None,
) -> dict[str, Any]:
    if route == "individual" and (school_id is not None or class_id is not None):
        raise HTTPException(422, detail={"code": "individual_route_has_no_school_cohort"})
    return await build_term_report(
        session, period, route=route, school_id=school_id, class_id=class_id
    )


@router.get("/api/ops/term-report")
async def term_json(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> JSONResponse:
    data = await capture(session, period, route, school_id, class_id)
    return JSONResponse(
        data,
        status_code=503 if data["status"] == "unavailable" else 200,
        headers={
            "Cache-Control": "no-store",
            "Vary": "Authorization, X-Nevo-Ops-Key",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/ops/media-usage/view/term-report", response_class=HTMLResponse)
async def term_html(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    data = await capture(session, period, route, school_id, class_id)
    response = html(render(data, period))
    response.status_code = 503 if data["status"] == "unavailable" else 200
    return response


@router.get("/api/ops/term-report/report.md")
async def term_markdown(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> Response:
    data = await capture(session, period, route, school_id, class_id)
    return Response(
        markdown_report(data),
        status_code=503 if data["status"] == "unavailable" else 200,
        media_type="text/markdown",
        headers={
            "Content-Disposition": 'attachment; filename="nevo-term-report.md"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Authorization, X-Nevo-Ops-Key",
        },
    )


@router.get("/api/ops/media-usage/view/operations-overview", response_class=HTMLResponse)
async def operations_overview(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    data = await capture(session, period, route, school_id, class_id)
    response = html(render_overview(data, period))
    response.status_code = 503 if data["status"] == "unavailable" else 200
    return response
