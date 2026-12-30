"""The school's reports (S94): the list, the exports, and the four learning reports."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.dependencies import DatabaseSession
from nevo.api.permissions import RequireScope
from nevo.api.response_models import CamelResponse
from nevo.db.models.account import School, User
from nevo.db.models.signal_event import LessonSession
from nevo.domain.accounts.classes import SESSION_STARTS_IN_MONTH, academic_session
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.intelligence.compliance_audit import render_text_pdf
from nevo.onboarding.service import _current_term_label
from nevo.parents.subject_reader import TERM_DATES_KEY, _dates
from nevo.reports import learning, usage
from nevo.student_roster.class_moves import school_today
from nevo.transformation_metrics import service as cohorts
from nevo.transformation_metrics.service import WITHHELD_LABEL

router = APIRouter(prefix="/api/v1", tags=["admin"])
OversightScope = Annotated[PermissionSnapshot, Depends(RequireScope(PermissionScope.OVERSIGHT))]
FromDay = Annotated[date | None, Query(alias="from", description="First day, school time.")]
ToDay = Annotated[date | None, Query(alias="to", description="Last day, school time, included.")]
LAGOS = ZoneInfo("Africa/Lagos")


def day_start(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=LAGOS)


def checked_period(first: date | None, last: date | None) -> None:
    if first and last and first > last:
        raise HTTPException(
            status_code=422,
            detail={"code": "period_backwards", "message": "The first day is after the last."},
        )


async def _school(session: AsyncSession, actor: PermissionSnapshot) -> School:
    school = await session.get(School, actor.school_id) if actor.school_id else None
    if school is None:
        raise HTTPException(status_code=403, detail="School context required")
    return school


def _term_start(school: School, today: date) -> date:
    """This term's first day; the school year's where no term dates are set."""

    begun = [
        day for day in _dates((school.academic_config or {}).get(TERM_DATES_KEY)) if day <= today
    ]
    if begun:
        return max(begun)
    return date(int(academic_session(today)[:4]), SESSION_STARTS_IN_MONTH, 1)


class ReportListItem(CamelResponse):
    key: str
    name: str
    description: str
    formats: tuple[Literal["pdf", "csv"], ...] = ("pdf", "csv")


class ReportList(CamelResponse):
    #: False until a learner here has opened a lesson: D09's "Reports will
    #: build as your school gets going".
    ready: bool
    term_label: str | None
    period_from: date
    period_to: date
    reports: list[ReportListItem]


@router.get("/reports", response_model=ReportList)
async def list_reports(actor: OversightScope, session: DatabaseSession) -> ReportList:
    school, today = await _school(session, actor), school_today()
    ready = await session.scalar(
        select(exists().where(LessonSession.student_id == User.id, User.school_id == school.id))
    )
    return ReportList(
        ready=bool(ready),
        term_label=_current_term_label(school, today),
        period_from=_term_start(school, today),
        period_to=today,
        reports=[
            ReportListItem(key=item.key, name=item.name, description=item.description)
            for item in usage.REPORTS
        ],
    )


@router.get(
    "/reports/{key}/export",
    response_class=Response,
    responses={
        200: {
            "description": "The file.",
            "content": {"application/pdf": {}, "text/csv": {}},
        },
        404: {"description": "No report of that name."},
    },
)
async def export_report(
    key: str,
    actor: OversightScope,
    session: DatabaseSession,
    file_format: Annotated[Literal["pdf", "csv"], Query(alias="format")] = "pdf",
    first: FromDay = None,
    last: ToDay = None,
) -> Response:
    """One report as a file. Term to date unless ``from`` and ``to`` say otherwise."""

    report = next((item for item in usage.REPORTS if item.key == key), None)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    checked_period(first, last)
    school, today = await _school(session, actor), school_today()
    first, last = first or _term_start(school, today), last or today
    table = await report.build(
        session,
        school.id,
        usage.Period(since=day_start(first), until=day_start(last + timedelta(days=1))),
    )
    name = f"nevo-{key}-{last.isoformat()}.{file_format}"
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}
    if file_format == "csv":
        return Response(usage.as_csv(table), media_type="text/csv; charset=utf-8", headers=headers)
    lines = [school.name, f"{first.isoformat()} to {last.isoformat()}", "", *usage.as_lines(table)]
    return Response(
        render_text_pdf(report.name, lines), media_type="application/pdf", headers=headers
    )


class LearningReport(CamelResponse):
    """One of the four. Its figures are whole percentages, null unless available."""

    #: withheld: too few learners for a figure to describe a group.
    #: no_evidence: nothing recorded yet, the card's empty state.
    state: learning.State
    withheld_label: str | None = None


class BaselineReport(LearningReport):
    secure_at_start: int | None = None
    secure_now: int | None = None


class DepthReport(LearningReport):
    knowing_and_understanding: int | None = None
    application: int | None = None
    analysis_and_evaluation: int | None = None


class RetentionReport(LearningReport):
    held: int | None = None
    needed_another_look: int | None = None


class FurthestBehindReport(LearningReport):
    """The quarter who started with least secure, the rest, and the points between.

    Each gap is the difference of the two shares as given here (S214).
    """

    rest_secure_at_start: int | None = None
    rest_secure_now: int | None = None
    lowest_secure_at_start: int | None = None
    lowest_secure_now: int | None = None
    gap_at_start: int | None = None
    gap_now: int | None = None


class LearningReportsResponse(CamelResponse):
    #: Null for the whole school.
    year_group: str | None
    #: Null: since each learner's first recorded answer on each concept.
    period_from: date | None
    period_to: date
    from_the_start_to_now: BaselineReport
    depth_of_understanding: DepthReport
    did_it_hold: RetentionReport
    furthest_behind: FurthestBehindReport


async def cohort_of(
    session: AsyncSession, school_id: UUID, year_group: str | None
) -> tuple[str | None, list[UUID]]:
    label = " ".join((year_group or "").split()) or None
    if label is None:
        return None, await cohorts.school_learner_ids(session, school_id)
    return label, await cohorts.year_group_learner_ids(session, school_id, label)


@router.get("/reports/learning", response_model=LearningReportsResponse)
async def learning_reports(
    actor: OversightScope,
    session: DatabaseSession,
    year_group: Annotated[str | None, Query(alias="yearGroup")] = None,
    first: FromDay = None,
    last: ToDay = None,
) -> LearningReportsResponse:
    """D09b's four, for the school or one year group (L148), read as they stand now."""

    checked_period(first, last)
    school = await _school(session, actor)
    label, learners = await cohort_of(session, school.id, year_group)
    until = last or school_today()
    found = await learning.learning_reports(
        session,
        learners,
        since=day_start(first) if first else None,
        until=day_start(until + timedelta(days=1)),
    )

    def said(finding: learning.Finding, names: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "state": finding.state,
            "withheld_label": WITHHELD_LABEL if finding.state == "withheld" else None,
            **{(names or {}).get(key, key): value for key, value in finding.percent.items()},
        }

    return LearningReportsResponse(
        year_group=label,
        period_from=first,
        period_to=until,
        from_the_start_to_now=BaselineReport(**said(found.baseline)),
        depth_of_understanding=DepthReport(
            **said(
                found.depth,
                {"knowledge": "knowing_and_understanding", "analysis": "analysis_and_evaluation"},
            )
        ),
        did_it_hold=RetentionReport(**said(found.retention)),
        furthest_behind=FurthestBehindReport(**said(found.furthest_behind)),
    )
