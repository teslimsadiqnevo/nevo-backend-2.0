"""Your agreements: what this account accepted, which version, and when (S192).

A /me learner sees their terms, an administrator their school's documents, and
a parent the consent they gave for each child. Only what was recorded is
reported as accepted: where nothing recorded an acceptance, the version and the
day are null rather than assumed.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.api.parent_rights import _can_withdraw
from nevo.api.product_common import ADMIN_ROLES, actor_user
from nevo.api.response_models import CamelResponse
from nevo.compliance import documents
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ParentLink
from nevo.db.models.product import DpaAcceptance, SchoolAgreement
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType

router = APIRouter(prefix="/api/v1", tags=["system"])


class AgreementRow(CamelResponse):
    #: learner_terms, acceptable_use, school_terms, data_sharing_agreement or
    #: consent_statement.
    document: str
    title: str
    #: Null where nothing recorded an acceptance.
    accepted_version: str | None = None
    accepted_at: datetime | None = None
    #: A school's agreement: the administrator who accepted it.
    accepted_by_name: str | None = None
    current_version: str
    #: When the current version takes effect. Null for a version older than 1.0.
    effective_date: date | None = None
    #: True when the version accepted is the current one. Null when none was.
    is_current: bool | None = None
    #: A parent's rows only: one per child and consent.
    student_id: UUID | None = None
    child_first_name: str | None = None
    consent_type: ConsentType | None = None
    consent_status: ConsentStatus | None = None


class AgreementsResponse(CamelResponse):
    agreements: list[AgreementRow] = Field(default_factory=list)


def _row(
    document: documents.LegalDocument,
    *,
    accepted: str | None = None,
    accepted_at: datetime | None = None,
    **rest: Any,
) -> AgreementRow:
    edition = document.edition()
    current = document.version()
    return AgreementRow(
        document=document.key,
        title=document.title,
        accepted_version=accepted,
        accepted_at=accepted_at,
        current_version=current,
        effective_date=edition.effective if edition else None,
        is_current=accepted == current if accepted else None,
        **rest,
    )


def _learner(user: User) -> list[AgreementRow]:
    # The learner's terms say the acceptable use policy forms part of them and
    # is agreed to when they are accepted, so one acceptance covers both. Only
    # the terms' version is stored; the policy's is the one in force that day.
    accepted_at = user.terms_accepted_at
    policy = user.terms_version
    if policy is not None and accepted_at is not None:
        policy = documents.ACCEPTABLE_USE.version(accepted_at.astimezone(documents.LAGOS).date())
    return [
        _row(documents.LEARNER_TERMS, accepted=user.terms_version, accepted_at=accepted_at),
        _row(documents.ACCEPTABLE_USE, accepted=policy, accepted_at=accepted_at),
    ]


def _name(user: User | None) -> str | None:
    if user is None:
        return None
    return " ".join(part for part in (user.first_name, user.last_name) if part) or None


async def _school(session: AsyncSession, school_id: UUID) -> list[AgreementRow]:
    found = (
        await session.execute(
            select(DpaAcceptance, User)
            .outerjoin(User, User.id == DpaAcceptance.accepted_by_user_id)
            .where(DpaAcceptance.school_id == school_id)
            .order_by(DpaAcceptance.accepted_at.desc())
            .limit(1)
        )
    ).first()
    acceptance, admin = found if found else (None, None)
    # Agreed to by paying, and kept when the school was activated (S201). Null
    # for a school activated before 29 December 2026.
    paid: dict[str, tuple[SchoolAgreement, User]] = {}
    for agreement, payer in (
        await session.execute(
            select(SchoolAgreement, User)
            .join(User, User.id == SchoolAgreement.accepted_by_user_id)
            .where(SchoolAgreement.school_id == school_id)
            .order_by(SchoolAgreement.accepted_at)
        )
    ).tuples():
        paid[agreement.document] = (agreement, payer)

    def by_paying(document: documents.LegalDocument) -> AgreementRow:
        agreement, payer = paid.get(document.key, (None, None))
        return _row(
            document,
            accepted=agreement.version if agreement else None,
            accepted_at=agreement.accepted_at if agreement else None,
            accepted_by_name=_name(payer),
        )

    return [
        by_paying(documents.SCHOOL_TERMS),
        _row(
            documents.DATA_SHARING,
            accepted=acceptance.version if acceptance else None,
            accepted_at=acceptance.accepted_at if acceptance else None,
            accepted_by_name=_name(admin),
        ),
        by_paying(documents.ACCEPTABLE_USE),
    ]


async def _parent(session: AsyncSession, parent_id: UUID) -> list[AgreementRow]:
    children = (
        await session.execute(
            select(User)
            .join(ParentLink, ParentLink.student_id == User.id)
            .where(ParentLink.parent_id == parent_id)
            .distinct()
        )
    ).scalars()
    rows: list[AgreementRow] = []
    for child in sorted(children, key=lambda item: (item.first_name or "", str(item.id))):
        records = await session.scalars(
            select(ConsentRecord)
            .where(
                ConsentRecord.subject_user_id == child.id,
                ConsentRecord.confirmed_at.is_not(None),
            )
            .order_by(ConsentRecord.consent_type)
        )
        for record in list(records):
            # Another guardian's consent is theirs, not this parent's agreement.
            if not await _can_withdraw(session, child.id, parent_id, record):
                continue
            rows.append(
                _row(
                    documents.consent_document(record.consent_type),
                    accepted=record.notice_version,
                    accepted_at=record.confirmed_at,
                    student_id=child.id,
                    child_first_name=child.first_name,
                    consent_type=record.consent_type,
                    consent_status=record.status,
                )
            )
    return rows


@router.get(
    "/agreements/me",
    response_model=AgreementsResponse,
    responses={403: {"description": "agreements_not_available: a teacher or a school's learner"}},
)
async def my_agreements(
    principal: PrincipalDependency, session: DatabaseSession
) -> AgreementsResponse:
    """What this account accepted: a /me learner, an administrator or a parent."""

    user = await actor_user(session, principal)
    role = user.role.value
    if role == "parent_guardian":
        return AgreementsResponse(agreements=await _parent(session, user.id))
    if role in ADMIN_ROLES and user.school_id is not None:
        return AgreementsResponse(agreements=await _school(session, user.school_id))
    if role == "student" and user.account_type == "individual":
        return AgreementsResponse(agreements=_learner(user))
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "agreements_not_available",
            "message": "This account has no agreements of its own.",
        },
    )
