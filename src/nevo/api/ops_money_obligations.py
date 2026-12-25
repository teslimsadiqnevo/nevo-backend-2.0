"""Money and obligation evidence from authoritative retained records."""

import asyncio
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Any, TypedDict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from nevo.api.dependencies import DatabaseSession
from nevo.api.media_ops import ViewPeriod, html, ops_access
from nevo.api.ops_outcomes import Route
from nevo.ops.dashboard.money_obligations import render, term_report
from nevo.ops.dashboard.shell import Period
from nevo.ops.individual_finance_report import build_individual_finance_report
from nevo.ops.obligations_report import build_obligations_report
from nevo.ops.school_finance_report import build_school_finance_report
from nevo.payments.config import PaystackSettings

router = APIRouter(tags=["operations"], dependencies=[Depends(ops_access)])


class ReportOptions(TypedDict):
    since: datetime
    until: datetime
    route: Route
    school_id: UUID | None
    class_id: UUID | None


def payment_configuration() -> dict[str, Any]:
    observed = datetime.now(UTC).isoformat()
    try:
        settings = PaystackSettings()
        return {
            "status": "configured" if settings.secret_key is not None else "not_configured",
            "mode": settings.mode,
            "asOf": observed,
            "basis": (
                "current configuration only; not historical transaction mode or a payment probe"
            ),
        }
    except ValidationError:
        return {"status": "invalid_configuration", "mode": None, "asOf": observed}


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
            individual = await build_individual_finance_report(session, **options)
            school = await build_school_finance_report(session, **options)
            obligations = await build_obligations_report(session, **options)
    except ValueError as error:
        if str(error) != "report_row_limit_exceeded":
            raise
        raise HTTPException(
            422,
            detail={
                "code": "money_obligations_report_too_large",
                "message": "Choose a shorter period or a school/class filter.",
            },
        ) from error
    except (TimeoutError, SQLAlchemyError) as error:
        raise HTTPException(
            503, detail={"code": "money_obligations_evidence_unavailable"}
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
        "individualFinance": individual,
        "schoolFinance": school,
        "obligations": obligations,
        "currentPaymentConfiguration": payment_configuration(),
        "interpretation": [
            "Period issue/payment activity and current invoice or entitlement state differ.",
            "Stored historical test/live mode is separate from today's payment configuration.",
            "Currencies and minor units remain separate; provider estimates are not "
            "product revenue.",
            "Refunds, reversals and duplicate records follow their own retained evidence.",
            "A recorded resolution timestamp does not prove a request was fulfilled and delivered.",
            "Consent state does not establish that a cross-border transfer occurred.",
            "Missing policy clocks, incident workflow and attribution remain unavailable.",
        ],
    }


@router.get("/api/ops/money-obligations")
async def operations_json(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> dict[str, Any]:
    return await build_report(session, period, route, school_id, class_id)


@router.get("/api/ops/media-usage/view/money-obligations", response_class=HTMLResponse)
async def operations_html(
    session: DatabaseSession,
    period: ViewPeriod,
    route: Route = "all",
    school_id: Annotated[UUID | None, Query(alias="schoolId")] = None,
    class_id: Annotated[UUID | None, Query(alias="classId")] = None,
) -> HTMLResponse:
    return html(render(await build_report(session, period, route, school_id, class_id), period))


@router.get("/api/ops/money-obligations/report.md")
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
            "Content-Disposition": 'attachment; filename="nevo-money-obligations.md"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Authorization, X-Nevo-Ops-Key",
        },
    )
