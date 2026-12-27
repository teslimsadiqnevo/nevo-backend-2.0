from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ai_gateway.errors import AiGatewayError, ProviderUnavailableError, SchedulerClosedError
from nevo.api.ai_gateway import public_ai_error
from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.learning_support import require_learning_support
from nevo.api.product_common import actor_user, require_student_access
from nevo.api.response_models import CamelResponse
from nevo.db.models.export import IepExport, IepExportShare
from nevo.domain.accounts.vocabulary import UserRole
from nevo.domain.exports.entities import IepExportRecord, IepExportShareRecord
from nevo.domain.exports.vocabulary import IepExportShareStatus, IepExportStatus
from nevo.exports.errors import (
    ExportAlreadyFinalError,
    ExportNotFoundError,
    ExportPermissionError,
    ExportReviewRequiredError,
    ExportShareRequiresFinalError,
    ExportWorkflowError,
    ParentShareTargetError,
)
from nevo.exports.service import IepExportService

router = APIRouter(prefix="/api/v1/exports", tags=["exports"])


class CreateIepExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    student_id: UUID = Field(alias="studentId")
    period_start: date = Field(alias="periodStart")
    period_end: date = Field(alias="periodEnd")

    @model_validator(mode="after")
    def validate_period(self) -> "CreateIepExportRequest":
        if self.period_end < self.period_start:
            raise ValueError("periodEnd must be on or after periodStart")
        return self


class UpdateIepExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    export_content: str | None = Field(
        default=None,
        alias="exportContent",
        min_length=1,
    )
    annotations: list[dict[str, object]] | None = None


class FinalizeIepExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    review_note: str | None = Field(default=None, alias="reviewNote", max_length=5_000)
    export_content: str | None = Field(
        default=None,
        alias="exportContent",
        min_length=1,
    )


class ShareIepExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    parent_id: UUID = Field(alias="parentId")


class IepExportResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    student_id: UUID = Field(alias="studentId")
    requested_by_user_id: UUID = Field(alias="requestedByUserId")
    period_start: date = Field(alias="periodStart")
    period_end: date = Field(alias="periodEnd")
    status: IepExportStatus
    export_content: str = Field(alias="exportContent")
    source_summary: dict[str, object] = Field(alias="sourceSummary")
    annotations: list[dict[str, object]]
    ai_gateway_call_id: UUID | None = Field(alias="aiGatewayCallId")
    reviewed_by_user_id: UUID | None = Field(alias="reviewedByUserId")
    reviewed_at: datetime | None = Field(alias="reviewedAt")
    review_note: str | None = Field(alias="reviewNote")
    #: S93: "Prepared by" and the reviewer, by name; null if the account is gone.
    requested_by_name: str | None = Field(default=None, alias="requestedByName")
    reviewed_by_name: str | None = Field(default=None, alias="reviewedByName")
    #: S93: the document split at its headings, in order. A part before the
    #: first heading has heading null.
    sections: list["IepReportSection"] = Field(default_factory=list)

    @classmethod
    def from_record(cls, record: IepExportRecord) -> "IepExportResponse":
        return cls(
            id=record.id,
            student_id=record.student_id,
            requested_by_user_id=record.requested_by_user_id,
            period_start=record.period_start,
            period_end=record.period_end,
            status=record.status,
            export_content=record.export_content,
            source_summary=record.source_summary,
            annotations=list(record.annotations),
            ai_gateway_call_id=record.ai_gateway_call_id,
            reviewed_by_user_id=record.reviewed_by_user_id,
            reviewed_at=record.reviewed_at,
            review_note=record.review_note,
        )


class IepReportSection(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    heading: str | None
    body: str


def report_sections(markdown: str) -> list[IepReportSection]:
    """S93: the report's markdown split at its headings ("#" to "######")."""

    sections: list[IepReportSection] = []
    heading: str | None = None
    lines: list[str] = []

    def close() -> None:
        body = "\n".join(lines).strip()
        if heading is not None or body:
            sections.append(IepReportSection(heading=heading, body=body))

    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") and stripped.lstrip("#").startswith(" "):
            close()
            heading = stripped.lstrip("#").strip()
            lines = []
        else:
            lines.append(line)
    close()
    return sections


async def _named(session: AsyncSession, record: IepExportRecord) -> IepExportResponse:
    """The response with the preparer's and reviewer's names and the sections."""

    response = IepExportResponse.from_record(record)
    response.requested_by_name, response.reviewed_by_name = await _named_users(
        session, record.requested_by_user_id, record.reviewed_by_user_id
    )
    response.sections = report_sections(record.export_content)
    return response


class IepExportShareResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    export_id: UUID = Field(alias="exportId")
    student_id: UUID = Field(alias="studentId")
    parent_id: UUID = Field(alias="parentId")
    shared_by_user_id: UUID = Field(alias="sharedByUserId")
    status: IepExportShareStatus
    shared_at: datetime = Field(alias="sharedAt")

    @classmethod
    def from_record(
        cls,
        record: IepExportShareRecord,
    ) -> "IepExportShareResponse":
        return cls(
            id=record.id,
            export_id=record.export_id,
            student_id=record.student_id,
            parent_id=record.parent_id,
            shared_by_user_id=record.shared_by_user_id,
            status=record.status,
            shared_at=record.shared_at,
        )


def get_iep_export_service(request: Request) -> IepExportService:
    service = getattr(request.app.state, "iep_export_service", None)
    if not isinstance(service, IepExportService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Exports are temporarily unavailable.",
            },
        )
    return service


IepExportDependency = Annotated[IepExportService, Depends(get_iep_export_service)]


@router.post(
    "/iep",
    response_model=IepExportResponse,
    responses={
        403: {"description": "content_safety_blocked: the draft did not pass the safety review."},
        503: {
            "description": "safety_check_unavailable or provider_unavailable: the draft "
            "could not be written right now. Safe to retry."
        },
    },
)
async def create_iep_export(
    payload: CreateIepExportRequest,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
) -> IepExportResponse:
    actor = await require_student_access(session, principal, payload.student_id)
    await require_learning_support(session, actor)
    try:
        record = await service.create_draft(
            student_id=payload.student_id,
            period_start=payload.period_start,
            period_end=payload.period_end,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    except AiGatewayError as error:
        # S18. Drafting is the one export step that calls the model, and a
        # failure there (the safety check or the provider unreachable) used
        # to escape as a bare 500 the app could only show as "something went
        # wrong". It now says what failed, in the shape every other AI route
        # uses, and an outage is a 503 the app can offer to retry.
        raise _draft_failed(error) from error
    return await _named(session, record)


def _draft_failed(error: AiGatewayError) -> HTTPException:
    failure = public_ai_error(error, audience="teacher", about="report")
    if isinstance(error, (ProviderUnavailableError, SchedulerClosedError)):
        failure.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return failure


@router.get("/iep/{export_id}", response_model=IepExportResponse)
async def get_iep_export(
    export_id: UUID,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
) -> IepExportResponse:
    await _require_export_access(session, principal, export_id)
    try:
        record = await service.get_export(
            export_id=export_id,
            actor_role=principal.role,
        )
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    return await _named(session, record)


@router.patch("/iep/{export_id}", response_model=IepExportResponse)
async def update_iep_export(
    export_id: UUID,
    payload: UpdateIepExportRequest,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
) -> IepExportResponse:
    await _require_export_access(session, principal, export_id, staff_only=True)
    try:
        record = await service.update_draft(
            export_id=export_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
            export_content=payload.export_content,
            annotations=payload.annotations,
        )
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    return await _named(session, record)


@router.post("/iep/{export_id}/review", response_model=IepExportResponse)
async def review_iep_export(
    export_id: UUID,
    payload: FinalizeIepExportRequest,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
) -> IepExportResponse:
    await _require_export_access(session, principal, export_id, staff_only=True)
    try:
        record = await service.finalize(
            export_id=export_id,
            senco_user_id=principal.user_id,
            actor_role=principal.role,
            review_note=payload.review_note,
            export_content=payload.export_content,
        )
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    return await _named(session, record)


@router.post("/iep/{export_id}/share", response_model=IepExportShareResponse)
async def share_iep_export(
    export_id: UUID,
    payload: ShareIepExportRequest,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
) -> IepExportShareResponse:
    await _require_export_access(session, principal, export_id, staff_only=True)
    try:
        record = await service.share(
            export_id=export_id,
            parent_id=payload.parent_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    return IepExportShareResponse.from_record(record)


@router.get("/iep/{export_id}/shares", response_model=list[IepExportShareResponse])
async def list_iep_export_shares(
    export_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> list[IepExportShareResponse]:
    """Who this document has been shared with, and when.

    A school has to be able to answer "who has seen my child's record" - the
    parent asks it, and so does a regulator. Sharing was written down from
    the first day and there was no way to read it back, so the only record of
    a disclosure was the row nobody could see.
    """

    await _require_export_access(session, principal, export_id, staff_only=True)
    shares = await session.scalars(
        select(IepExportShare)
        .where(IepExportShare.export_id == export_id)
        .order_by(IepExportShare.shared_at.desc())
    )
    return [
        IepExportShareResponse(
            id=share.id,
            exportId=share.export_id,
            studentId=share.student_id,
            parentId=share.parent_id,
            sharedByUserId=share.shared_by_user_id,
            status=share.status,
            sharedAt=share.shared_at,
        )
        for share in shares
    ]


async def _require_export_access(
    session: DatabaseSession,
    principal: PrincipalDependency,
    export_id: UUID,
    *,
    staff_only: bool = False,
) -> IepExport:
    record = await session.get(IepExport, export_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export not found")
    actor = await actor_user(session, principal)
    if actor.role is UserRole.PARENT_GUARDIAN and not staff_only:
        shared = await session.scalar(
            select(IepExportShare.id).where(
                IepExportShare.export_id == export_id,
                IepExportShare.parent_id == actor.id,
            )
        )
        if shared is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export not found")
        return record
    await require_learning_support(session, actor)
    await require_student_access(session, principal, record.student_id)
    return record


def public_export_error(error: ExportWorkflowError) -> HTTPException:
    status_code = status.HTTP_400_BAD_REQUEST
    if isinstance(error, ExportNotFoundError):
        status_code = status.HTTP_404_NOT_FOUND
    if isinstance(
        error,
        (
            ExportPermissionError,
            ExportReviewRequiredError,
            ParentShareTargetError,
        ),
    ):
        status_code = status.HTTP_403_FORBIDDEN
    if isinstance(
        error,
        (
            ExportAlreadyFinalError,
            ExportShareRequiresFinalError,
        ),
    ):
        status_code = status.HTTP_409_CONFLICT
    return HTTPException(
        status_code=status_code,
        detail={
            "code": error.code,
            "message": error.public_message,
        },
    )


@router.get("/iep/{export_id}/report.pdf")
async def iep_export_pdf(
    export_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> Response:
    """S93: the report as a PDF, for the same readers as GET /exports/iep/{id}.

    A parent gets it only for a report shared with them. The PDF carries the
    period, who prepared and reviewed it, and the text as the school approved it.
    """

    from nevo.db.models.account import User
    from nevo.intelligence.compliance_audit import render_text_pdf

    record = await _require_export_access(session, principal, export_id)
    child = await session.get(User, record.student_id)
    names = await _named_users(session, record.requested_by_user_id, record.reviewed_by_user_id)
    child_name = " ".join(p for p in (child.first_name, child.last_name) if p) if child else ""
    lines = [
        f"Learner: {child_name}",
        f"Period: {record.period_start.isoformat()} to {record.period_end.isoformat()}",
        f"Prepared by: {names[0] or 'a member of staff'}",
        (
            f"Reviewed by: {names[1] or 'a member of staff'} "
            f"on {record.reviewed_at.date().isoformat()}"
            if record.reviewed_at
            else "Not yet reviewed (draft)"
        ),
        "",
    ]
    for section in report_sections(record.export_content):
        if section.heading:
            lines.extend([section.heading.upper(), ""])
        lines.extend([*section.body.splitlines(), ""])
    return Response(
        content=render_text_pdf("Learning support report", lines),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="iep-report-{export_id}.pdf"'},
    )


async def _named_users(session: AsyncSession, *user_ids: UUID | None) -> list[str | None]:
    from nevo.db.models.account import User

    names: list[str | None] = []
    for user_id in user_ids:
        user = await session.get(User, user_id) if user_id else None
        names.append(
            " ".join(p for p in (user.first_name, user.last_name) if p) or None if user else None
        )
    return names


student_router = APIRouter(prefix="/api/v1", tags=["exports"])


class IepExportListItem(CamelResponse):
    id: UUID
    status: IepExportStatus
    period_start: date
    period_end: date
    created_at: datetime
    requested_by_name: str | None = None
    #: Null while it is a draft.
    reviewed_at: datetime | None = None
    reviewed_by_name: str | None = None


@student_router.get("/students/{student_id}/iep-exports", response_model=list[IepExportListItem])
async def list_iep_exports(
    student_id: UUID, principal: PrincipalDependency, session: DatabaseSession
) -> list[IepExportListItem]:
    """S166: every report for this learner, newest first. Read one at /exports/iep/{id}."""

    actor = await require_student_access(session, principal, student_id)
    await require_learning_support(session, actor)
    records = await session.scalars(
        select(IepExport)
        .where(IepExport.student_id == student_id)
        .order_by(IepExport.created_at.desc())
    )
    items = []
    for record in list(records):
        requested, reviewed = await _named_users(
            session, record.requested_by_user_id, record.reviewed_by_user_id
        )
        items.append(
            IepExportListItem(
                id=record.id,
                status=record.status,
                period_start=record.period_start,
                period_end=record.period_end,
                created_at=record.created_at,
                requested_by_name=requested,
                reviewed_at=record.reviewed_at,
                reviewed_by_name=reviewed,
            )
        )
    return items


@student_router.get(
    "/students/{student_id}/iep-exports/latest",
    response_model=IepExportResponse,
    responses={404: {"description": "no_iep_report: nothing prepared for this learner yet."}},
)
async def latest_iep_export(
    student_id: UUID,
    principal: PrincipalDependency,
    service: IepExportDependency,
    session: DatabaseSession,
    report_status: Annotated[
        IepExportStatus | None,
        Query(
            alias="status",
            description="S166: final gives the latest approved report, whatever draft is newer.",
        ),
    ] = None,
) -> IepExportResponse:
    """S93: a learner's most recent report, final or draft, with its sections."""

    actor = await require_student_access(session, principal, student_id)
    await require_learning_support(session, actor)
    latest = await session.scalar(
        select(IepExport.id)
        .where(
            IepExport.student_id == student_id,
            *([IepExport.status == report_status] if report_status else []),
        )
        .order_by(IepExport.created_at.desc())
        .limit(1)
    )
    if latest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "no_iep_report", "message": "No report yet for this learner."},
        )
    try:
        record = await service.get_export(export_id=latest, actor_role=principal.role)
    except ExportWorkflowError as error:
        raise public_export_error(error) from error
    return await _named(session, record)
