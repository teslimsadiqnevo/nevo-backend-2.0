"""Consent collected on paper, recorded as the parent's rather than the school's.

Two things are wrong today and this closes both. A school with four hundred
children will not get four hundred email replies, so the children whose
parents never answered cannot learn - and where a school does confirm on a
parent's behalf, the record names the school administrator, so it does not
identify who consented at all.

Digital stays the default. This is the second route, and the record it writes
carries what the definition of a consent record asks for: who signed, their
relationship to the child, the date they signed, the method, the version of
the notice they were shown, and who uploaded the form.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.consent import written
from nevo.consent.written import NOTICE_VERSION, render_consent_form
from nevo.db.models.account import School
from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentType

router = APIRouter(prefix="/api/v1", tags=["consent"])

SCHOOL_ROLES = {"senco_admin", "other_admin", "teacher"}


class WrittenConsentResponse(CamelResponse):
    """What was recorded, in the terms the record now holds."""

    student_id: UUID
    consent_types: list[ConsentType]
    parent_name: str
    parent_relationship: str
    signed_on: date
    notice_version: str
    method: ConsentMethod
    evidence_storage_path: str | None
    uploaded_by: UUID
    uploaded_at: datetime
    #: True when the parent was told, which is how a withdrawal stays as easy
    #: as consenting for a parent who never touches the platform.
    parent_notified: bool
    consent_holder_link_id: UUID | None = None


@router.get("/consents/form", response_class=Response)
async def download_consent_form(
    principal: PrincipalDependency,
    session: DatabaseSession,
    student_id: Annotated[UUID | None, Query(alias="studentId")] = None,
) -> Response:
    """The form Nevo supplies, printable at any time.

    Nevo's rather than the school's, because a school's own permission slip
    does not mention that lesson text is processed outside Nigeria, and that
    line has to be on the page a parent signs.
    """

    actor = await require_school_actor(session, principal, roles=SCHOOL_ROLES)
    school = await session.get(School, actor.school_id)
    student_name = None
    if student_id is not None:
        try:
            student = await written.student_for_consent(session, actor, student_id)
        except written.StudentNotFound as error:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found") from error
        student_name = " ".join(part for part in (student.first_name, student.last_name) if part)
    pdf = render_consent_form(
        school_name=school.name if school else "Your school",
        student_name=student_name,
    )
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="nevo-consent-form.pdf"',
            "X-Nevo-Notice-Version": NOTICE_VERSION,
        },
    )


@router.post(
    "/students/{student_id}/consents/written",
    response_model=WrittenConsentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def record_written_consent(
    student_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    parent_name: Annotated[str, Form(alias="parentName", min_length=2, max_length=255)],
    parent_relationship: Annotated[
        str,
        Form(alias="parentRelationship", min_length=2, max_length=80),
    ],
    signed_on: Annotated[date, Form(alias="signedOn")],
    consent_types: Annotated[list[ConsentType], Form(alias="consentTypes")],
    consent_holder_link_id: Annotated[UUID | None, Form(alias="consentHolderLinkId")] = None,
    notice_version: Annotated[
        str,
        Form(alias="noticeVersion", max_length=40),
    ] = NOTICE_VERSION,
    form: Annotated[UploadFile | None, File()] = None,
) -> WrittenConsentResponse:
    """Record a signed form, with the parent named as the person who consented.

    The school is recorded as the uploader, not as the consenting party. Those
    are different facts and the record now keeps them apart.
    """

    actor = await require_school_actor(session, principal, roles=SCHOOL_ROLES)
    try:
        student = await written.student_for_consent(session, actor, student_id)
    except written.StudentNotFound as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found") from error

    storage_path = None
    if form is not None:
        raw = await form.read()
        try:
            storage_path = await written.store_evidence(
                student_id, filename=form.filename, content_type=form.content_type, raw=raw
            )
        except written.UnsupportedEvidence as error:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail={
                    "code": "unsupported_evidence",
                    "message": (
                        "Upload a photograph or a PDF of the signed form. A phone photograph is fine."
                    ),
                },
            ) from error
        except written.EvidenceTooLarge as error:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": "evidence_too_large",
                    "message": "That file is very large. A photograph of the page is enough.",
                },
            ) from error

    try:
        recorded = await written.record_written_consent(
            session,
            actor=actor,
            student=student,
            parent_name=parent_name,
            parent_relationship=parent_relationship,
            signed_on=signed_on,
            consent_types=consent_types,
            consent_holder_link_id=consent_holder_link_id,
            notice_version=notice_version,
            storage_path=storage_path,
        )
    except written.ConsentHolderNotLinked as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "consent_holder_not_linked"},
        ) from error
    except written.SignedInFuture as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "signed_in_the_future",
                "message": "Check the date on the form: it is later than today.",
            },
        ) from error
    except written.ConsentWithdrawn as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "consent_withdrawn",
                "message": (
                    "This parent has withdrawn consent for this learner. "
                    "Only they can give it again, from their own Nevo "
                    "account. A form cannot restore it."
                ),
                "consentType": error.consent_type.value,
            },
        ) from error

    await session.commit()
    return WrittenConsentResponse(
        student_id=recorded.student_id,
        consent_types=recorded.consent_types,
        parent_name=recorded.parent_name,
        parent_relationship=recorded.parent_relationship,
        signed_on=recorded.signed_on,
        notice_version=recorded.notice_version,
        method=ConsentMethod.WRITTEN,
        evidence_storage_path=recorded.evidence_storage_path,
        uploaded_by=recorded.uploaded_by,
        uploaded_at=recorded.uploaded_at,
        parent_notified=recorded.parent_notified,
        consent_holder_link_id=recorded.consent_holder_link_id,
    )
