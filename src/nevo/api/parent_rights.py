"""A parent withdraws from inside their account, not from an expiring link.

Withdrawal has to be no harder than giving consent. It was harder: the only
route was the link in the original email, which stopped working after the
invitation expired, and a parent signed into their own dashboard had no way
to do it at all. So a parent who consented in September and changed their
mind in November had no route, which is the opposite of what was promised.

These endpoints are the parent's own. They need no token, only their session,
and they cover the three rights the agreement names: withdraw, object, and
ask for the data held.
"""

from __future__ import annotations

from typing import Annotated
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.parents import ParentDependency
from nevo.api.response_models import CamelResponse
from nevo.consent import parent_rights
from nevo.domain.accounts.vocabulary import ConsentStatus, ConsentType
from nevo.domain.consent.vocabulary import ParentRightType

router = APIRouter(prefix="/api/v1/parents/me", tags=["consent"])


class ConsentHeld(CamelResponse):
    """One consent, in the parent's own terms."""

    consent_type: ConsentType
    status: ConsentStatus
    decided_at: datetime | None
    #: True when withdrawing this one stops their child using Nevo. Said
    #: plainly, so a parent is never surprised by what a button does.
    stops_access: bool
    can_withdraw: bool
    #: S44. True only for a withdrawn consent that can still be given back:
    #: false once the child's data purge is scheduled or has run, whoever
    #: withdrew it. Ownership is canWithdraw's question, not this one; the
    #: restore button needs both.
    restorable: bool = False


class ChildConsents(CamelResponse):
    student_id: UUID
    student_first_name: str | None
    consents: list[ConsentHeld]


class WithdrawalRequest(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: Annotated[UUID, Field(alias="studentId")]
    #: Which consents to withdraw. Omitted means all of them, which is what a
    #: parent pressing "withdraw my consent" means.
    consent_types: Annotated[
        list[ConsentType] | None,
        Field(default=None, alias="consentTypes"),
    ] = None
    reason: Annotated[str | None, Field(default=None, max_length=1000)] = None


class RestoreRequest(BaseModel):
    """Which consents a parent is giving back.

    The same shape as a withdrawal and deliberately its own model: a client
    generated off a route whose body is called WithdrawalRequest reads as
    though it withdraws.
    """

    model_config = CAMEL_CONFIG

    student_id: Annotated[UUID, Field(alias="studentId")]
    #: Omitted means every consent this parent withdrew, which is what a
    #: parent pressing "give permission again" means.
    consent_types: Annotated[
        list[ConsentType] | None,
        Field(default=None, alias="consentTypes"),
    ] = None
    reason: Annotated[str | None, Field(default=None, max_length=1000)] = None


class RightRequest(BaseModel):
    model_config = CAMEL_CONFIG

    student_id: Annotated[UUID, Field(alias="studentId")]
    reason: Annotated[str | None, Field(default=None, max_length=1000)] = None


class RightOutcome(CamelResponse):
    request_id: UUID
    request_type: ParentRightType
    student_id: UUID
    #: What changed as a result, in words the parent can check against what
    #: they were told would happen.
    effect: str
    withdrawn_types: list[ConsentType] = Field(default_factory=list)
    #: Consents given back, for the restore route. Kept separate from
    #: withdrawn_types rather than reusing it: a client reading
    #: "withdrawnTypes" off a restore would report the opposite of what
    #: happened to the parent who just did it.
    restored_types: list[ConsentType] = Field(default_factory=list)
    recorded_at: datetime


def _outcome(result: parent_rights.RightOutcomeResult) -> RightOutcome:
    return RightOutcome(
        request_id=result.request_id,
        request_type=result.request_type,
        student_id=result.student_id,
        effect=result.effect,
        withdrawn_types=result.withdrawn_types,
        restored_types=result.restored_types,
        recorded_at=result.recorded_at,
    )


def _child_not_linked() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "child_not_linked", "message": "That is not your child's record."},
    )


@router.get("/consents", response_model=list[ChildConsents])
async def my_consents(
    parent_id: ParentDependency,
    session: DatabaseSession,
) -> list[ChildConsents]:
    """What this parent has agreed to, per child.

    A parent cannot withdraw what they cannot see, so the list comes first.
    """

    rows = await parent_rights.my_consents(session, parent_id)
    return [
        ChildConsents(
            student_id=row.student_id,
            student_first_name=row.student_first_name,
            consents=[
                ConsentHeld(
                    consent_type=consent.consent_type,
                    status=consent.status,
                    decided_at=consent.decided_at,
                    stops_access=consent.stops_access,
                    can_withdraw=consent.can_withdraw,
                    restorable=consent.restorable,
                )
                for consent in row.consents
            ],
        )
        for row in rows
    ]


@router.post("/consents/withdraw", response_model=RightOutcome)
async def withdraw_consent(
    payload: WithdrawalRequest,
    parent_id: ParentDependency,
    session: DatabaseSession,
) -> RightOutcome:
    """Withdraw, from the parent's own account, at any time.

    Withdrawing the consent a learner cannot start without suspends the child
    immediately, which is what the consent screen promised. Withdrawing only
    the cross-border transfer does not: the child keeps learning, and the
    school is left to decide what to do about material that cannot be sent
    abroad.
    """

    try:
        result = await parent_rights.withdraw_consent(
            session,
            parent_id=parent_id,
            student_id=payload.student_id,
            consent_types=payload.consent_types,
            reason=payload.reason,
        )
    except parent_rights.ChildNotLinked as error:
        raise _child_not_linked() from error
    except parent_rights.ConsentBelongsToAnotherGuardian as error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "consent_belongs_to_another_guardian",
                "message": (
                    "Another of this child's grown-ups gave this permission, so "
                    "only they can take it back. Speak to them, or to the school."
                ),
                "consentTypes": error.consent_types,
            },
        ) from error
    except parent_rights.ConsentDecisionBelongsToAnotherGuardian as error:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "consent_decision_belongs_to_another_guardian",
                "message": "Only the guardian who gave this consent can withdraw it.",
            },
        ) from error
    return _outcome(result)


@router.post(
    "/consents/restore",
    response_model=RightOutcome,
    responses={
        409: {
            "description": (
                "nothing_to_restore, or consent_not_restorable: the child's data "
                "purge is scheduled or has run (S44)"
            )
        }
    },
)
async def restore_consent(
    payload: RestoreRequest,
    parent_id: ParentDependency,
    session: DatabaseSession,
) -> RightOutcome:
    """Give back a consent this parent withdrew.

    Withdrawal was terminal, and not on purpose. Three things each correctly
    refuse to overrule a withdrawal - the school's confirm paths, the written
    consent form, and the refusal record that stops the school asking the
    same parent again - and together they left no route back at all. A parent
    who withdrew in November and changed their mind in January had to ask the
    school to do something the school is specifically forbidden to do.

    So the way back is the parent's own, like the way out. Restoring also
    clears the refusal: it exists so the school does not keep asking someone
    who said no, and a parent saying yes here has answered.
    """

    try:
        result = await parent_rights.restore_consent(
            session,
            parent_id=parent_id,
            student_id=payload.student_id,
            consent_types=payload.consent_types,
            reason=payload.reason,
        )
    except parent_rights.ChildNotLinked as error:
        raise _child_not_linked() from error
    except parent_rights.ConsentNotRestorable as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "consent_not_restorable",
                "message": (
                    "This permission can no longer be given back, because your "
                    "child's information is being deleted. Speak to the school."
                ),
            },
        ) from error
    except parent_rights.ConsentDecisionBelongsToAnotherGuardian as error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "consent_decision_belongs_to_another_guardian",
                "message": (
                    "Another of this child's grown-ups took this permission "
                    "back, so only they can give it again. Speak to them, or to "
                    "the school."
                ),
            },
        ) from error
    except parent_rights.NothingToRestore as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "nothing_to_restore",
                "message": "There is no withdrawn permission here to give back.",
            },
        ) from error
    return _outcome(result)


@router.post("/objections", response_model=RightOutcome)
async def object_to_processing(
    payload: RightRequest,
    parent_id: ParentDependency,
    session: DatabaseSession,
) -> RightOutcome:
    """Object without withdrawing.

    A separate right, and deliberately not a withdrawal: a parent may want
    Nevo to stop doing one thing while their child keeps learning. It is
    recorded for the school to answer rather than acted on automatically,
    because only the school knows what it is being asked to stop.
    """

    try:
        result = await parent_rights.record_right(
            session,
            parent_id=parent_id,
            student_id=payload.student_id,
            request_type=ParentRightType.OBJECT,
            reason=payload.reason,
            effect="Your objection has been sent to your child's school to answer.",
        )
    except parent_rights.ChildNotLinked as error:
        raise _child_not_linked() from error
    return _outcome(result)


@router.post("/data-requests", response_model=RightOutcome)
async def request_data(
    payload: RightRequest,
    parent_id: ParentDependency,
    session: DatabaseSession,
) -> RightOutcome:
    """Ask for the data held about their child."""

    try:
        result = await parent_rights.record_right(
            session,
            parent_id=parent_id,
            student_id=payload.student_id,
            request_type=ParentRightType.REQUEST_DATA,
            reason=payload.reason,
            effect="Your request has been sent to your child's school, who must answer it.",
        )
    except parent_rights.ChildNotLinked as error:
        raise _child_not_linked() from error
    return _outcome(result)
