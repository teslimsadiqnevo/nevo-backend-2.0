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

from datetime import UTC, date, datetime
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
from sqlalchemy import select

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.consent import written
from nevo.consent.written import NOTICE_VERSION, render_consent_form
from nevo.db.models.account import ConsentRecord, School
from nevo.db.models.consent import ParentLink
from nevo.domain.accounts.vocabulary import (
    ConsentMethod,
    ConsentStatus,
    ConsentType,
)
from nevo.domain.consent.vocabulary import ConsentConfirmationSource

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
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Student not found"
            ) from error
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Student not found"
        ) from error

    if consent_holder_link_id is not None:
        holder = await session.scalar(
            select(ParentLink).where(
                ParentLink.id == consent_holder_link_id,
                ParentLink.student_id == student_id,
                ParentLink.school_id == actor.school_id,
            )
        )
        if holder is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"code": "consent_holder_not_linked"},
            )
    if signed_on > datetime.now(UTC).date():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "signed_in_the_future",
                "message": "Check the date on the form: it is later than today.",
            },
        )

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
                        "Upload a photograph or a PDF of the signed form. A phone photograph "
                        "is fine."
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

    now = datetime.now(UTC)
    deduped_types = list(dict.fromkeys(consent_types))
    for consent_type in deduped_types:
        record = await session.scalar(
            select(ConsentRecord).where(
                ConsentRecord.subject_user_id == student_id,
                ConsentRecord.consent_type == consent_type,
            )
        )
        if record is None:
            record = ConsentRecord(subject_user_id=student_id, consent_type=consent_type)
            session.add(record)
        if record.status is ConsentStatus.WITHDRAWN:
            # A withdrawal a school can overrule is not a withdrawal.
            #
            # This wrote CONFIRMED over whatever was there, so uploading a
            # paper form lifted a suspension a parent had imposed - the one
            # school-side action that could, and nothing recorded that it
            # had happened. Suspension lifts on a fresh consent from that
            # parent and on nothing else.
            #
            # A form genuinely signed after the withdrawal is such a consent,
            # but we cannot tell that from a scan: the date is typed in by
            # the uploader and the signature is not checked against the
            # parent who withdrew. So this path refuses, and the parent
            # re-consents from their own account instead.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "consent_withdrawn",
                    "message": (
                        "This parent has withdrawn consent for this learner. "
                        "Only they can give it again, from their own Nevo "
                        "account. A form cannot restore it."
                    ),
                    "consentType": consent_type.value,
                },
            )
        record.status = ConsentStatus.CONFIRMED
        record.confirmation_source = ConsentConfirmationSource.SCHOOL
        record.confirmed_by_admin_id = actor.id
        record.confirmed_by_parent_id = None
        record.confirmed_via = ConsentMethod.WRITTEN
        record.confirmed_at = now
        record.last_actor_user_id = actor.id
        record.last_changed_at = now
        record.last_channel = ConsentMethod.WRITTEN.value
        # The part that was missing: who actually consented.
        record.parent_name_on_form = parent_name.strip()
        record.consent_holder_parent_link_id = consent_holder_link_id
        record.parent_relationship = parent_relationship.strip()
        record.signed_on = signed_on
        record.notice_version = notice_version
        record.evidence_storage_path = storage_path
        record.uploaded_by_user_id = actor.id
        record.uploaded_at = now
    notified = await written._tell_the_parent(session, student)
    await session.commit()
    return WrittenConsentResponse(
        student_id=student_id,
        consent_types=deduped_types,
        parent_name=parent_name.strip(),
        parent_relationship=parent_relationship.strip(),
        signed_on=signed_on,
        notice_version=notice_version,
        method=ConsentMethod.WRITTEN,
        evidence_storage_path=storage_path,
        uploaded_by=actor.id,
        uploaded_at=now,
        parent_notified=notified,
        consent_holder_link_id=consent_holder_link_id,
    )
