"""Upload, derive, confirm, pay, activate - in that order.

A school could create classes, add teachers and add students without paying
anything. The product was fully usable before money changed hands, which is a
revenue hole rather than a design gap.

So an upload now proposes rather than creates. Nevo reads the class names out
of whichever file arrives first and offers the list back; the school corrects
it; only then do classes and people exist, and only after the invoice is paid
does anyone hear from Nevo. The last step is refused by the server, not by a
hidden button, because a button is not a gate.

The application logic (deriving classes, proposing merges, assembling the
state a screen renders) and the persistence (every query and every
``nevo.db.models`` touch) live in ``nevo.onboarding.service`` and
``nevo.onboarding.repositories``; this router parses requests, calls through
``nevo.onboarding.wiring.build_onboarding_service``, and shapes responses.
Two small exceptions are called out where they happen: ``read_onboarding``
keeps its own lookup query, and the stage/invoice gates inside
``correct_derived_classes``, ``decide_class_merges``, ``stage_import`` and
``activate`` stay written out in full, because tests in
``tests/test_class_edits_stay_open_until_activation.py`` and
``tests/test_one_activation_rule_for_every_route.py`` read this module's own
source to confirm those gates are there.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from nevo.api.auth import PrincipalDependency
from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import covered_by_a_current_invoice, require_school_actor
from nevo.api.response_models import CamelResponse
from nevo.db.models.onboarding import SchoolOnboarding
from nevo.domain.billing.vocabulary import InvoiceStatus, PricingPlan
from nevo.domain.onboarding.entities import (
    ClassMergeProposalView,
    DeliveryFailureView,
    DerivedClassView,
    FoundTeacherView,
    ImportRecordView,
    MergeCandidateView,
    OnboardingSnapshot,
    RejectedRowView,
)
from nevo.domain.onboarding.vocabulary import OnboardingRowKind, OnboardingStage

#: Re-exported for backward compatibility: other modules and tests still
#: import these by name from here (``nevo.api.import_templates``,
#: ``nevo.api.product_admin``, and several tests listed in the module
#: docstring above import them from ``nevo.api.onboarding`` directly).
from nevo.onboarding.repositories import (  # noqa: F401
    _commit_classes,
    _create_person,
)
from nevo.onboarding.service import (
    REQUIRED_STUDENT_COLUMNS,  # noqa: F401
    REQUIRED_TEACHER_COLUMNS,  # noqa: F401
    STUDENT_COLUMNS,  # noqa: F401
    TEACHER_COLUMNS,  # noqa: F401
    _column,
    _current_term_label,  # noqa: F401
    _derived_classes,
    _merge_proposals,
    _parse_date,  # noqa: F401
    _read_rows,  # noqa: F401
)
from nevo.onboarding.wiring import build_onboarding_service

router = APIRouter(prefix="/api/v1/onboarding", tags=["onboarding"])
logger = logging.getLogger(__name__)

ADMIN_ROLES = {"senco_admin", "other_admin"}

#: Teachers are free; students are what a school pays for. Adding a teacher
#: after activation therefore costs nothing and adding a student does.
BILLABLE_KIND = OnboardingRowKind.STUDENT


class RejectedRow(CamelResponse):
    """Why one line of the file cannot be used, in terms of that line."""

    row_number: int
    field: str
    value: str
    reason: str
    #: S168: the file it came from, teacher or student, as
    #: PATCH /onboarding/rows/{kind}/{row_number} takes it.
    kind: OnboardingRowKind

    @classmethod
    def from_view(cls, view: RejectedRowView) -> RejectedRow:
        return cls(
            row_number=view.row_number,
            field=view.field,
            value=view.value,
            reason=view.reason,
            kind=view.kind,
        )


class DerivedClass(CamelResponse):
    """A class Nevo found in the file, with what it found in it."""

    name: str
    normalised_name: str
    year_group: str | None
    section: str | None
    student_count: int
    teacher_count: int
    #: What this class is taught, read out of the teacher file: every subject
    #: a teacher row named against this class. Empty where the school has not
    #: uploaded teachers yet. SCRUM-203, SCRUM-204.
    subjects: list[str] = Field(default_factory=list)
    #: True once this class exists as a row rather than as a proposal.
    committed: bool = False

    @classmethod
    def from_view(cls, view: DerivedClassView) -> DerivedClass:
        return cls(
            name=view.name,
            normalised_name=view.normalised_name,
            year_group=view.year_group,
            section=view.section,
            student_count=view.student_count,
            teacher_count=view.teacher_count,
            subjects=list(view.subjects),
        )


class MergeCandidate(CamelResponse):
    """One of the several spellings a single class arrived under."""

    name: str
    normalised_name: str
    student_count: int
    teacher_count: int

    @classmethod
    def from_view(cls, view: MergeCandidateView) -> MergeCandidate:
        return cls(
            name=view.name,
            normalised_name=view.normalised_name,
            student_count=view.student_count,
            teacher_count=view.teacher_count,
        )


class ClassMergeProposal(CamelResponse):
    """Several spellings of what looks like one class, for a person to settle.

    Not applied on its own. A four-hundred-row hand-maintained spreadsheet
    will carry JSS 2A, JSS2A, Jss 2a and JSS 2 A for one cohort, and guessing
    would be guessing at an invoice: the headcount per class is what the
    school pays, and a teacher assigned to one of four phantom classes sees a
    quarter of their students.
    """

    #: The key to answer with. Stable for the same set of spellings.
    key: str
    #: The name Nevo would keep, the most-used spelling winning.
    proposed_name: str
    candidates: list[MergeCandidate]
    #: Headcount of the merged class, which is what would be invoiced.
    student_count: int
    reason: str

    @classmethod
    def from_view(cls, view: ClassMergeProposalView) -> ClassMergeProposal:
        return cls(
            key=view.key,
            proposed_name=view.proposed_name,
            candidates=[MergeCandidate.from_view(item) for item in view.candidates],
            student_count=view.student_count,
            reason=view.reason,
        )


class FoundTeacherResponse(CamelResponse):
    name: str
    email: str | None
    classes: list[str]

    @classmethod
    def from_view(cls, view: FoundTeacherView) -> FoundTeacherResponse:
        return cls(name=view.name, email=view.email, classes=list(view.classes))


class DeliveryFailure(CamelResponse):
    """One invitation or consent request activation could not send. S53."""

    kind: Literal["teacher_invitation", "parent_request"]
    #: The teacher invited, or the child whose parent was asked.
    user_id: UUID
    #: That person's name, as the school uploaded it.
    name: str

    @classmethod
    def from_view(cls, view: DeliveryFailureView) -> DeliveryFailure:
        return cls(kind=view.kind, user_id=view.user_id, name=view.name)


class ImportRecord(CamelResponse):
    """The last file of one kind a school uploaded. L23."""

    kind: Literal["teacher", "student"]
    file_name: str
    #: Every data row in the file, used or rejected.
    row_count: int
    uploaded_at: datetime

    @classmethod
    def from_view(cls, view: ImportRecordView) -> ImportRecord:
        return cls(
            kind=view.kind,
            file_name=view.file_name,
            row_count=view.row_count,
            uploaded_at=view.uploaded_at,
        )


class OnboardingState(CamelResponse):
    """Everything the onboarding screens render, in one read."""

    stage: OnboardingStage
    classes: list[DerivedClass]
    teacher_count: int
    teachers_found: list[str] = Field(default_factory=list)
    teacher_details_found: list[FoundTeacherResponse] = Field(default_factory=list)
    student_count: int
    delivery_warnings: list[str] = Field(
        default_factory=list,
        description="One sentence per entry in deliveryFailures. Prefer deliveryFailures.",
    )
    #: What activation could not send, kept after activation. S53.
    delivery_failures: list[DeliveryFailure] = Field(default_factory=list)
    #: The last teacher file and the last student file, with their row counts.
    imports: list[ImportRecord] = Field(default_factory=list)
    #: Null until activation has run.
    teacher_invitations_sent: int | None = None
    parent_requests_sent: int | None = None
    rejected: list[RejectedRow]
    #: Spellings that look like one class, each needing a yes or no before the
    #: headcount can be confirmed. Empty once every one is settled.
    class_merges: list[ClassMergeProposal] = Field(default_factory=list)
    subject_spelling_questions: int = 0
    #: Null until the headcount is confirmed and priced.
    invoice_id: UUID | None = None
    amount_due: Decimal | None = None
    currency: str | None = None
    period_label: str | None = None
    #: What the school can do next, decided here rather than inferred by the
    #: console from which lists are empty.
    can_confirm: bool = False
    #: True once the roster is confirmed and no plan is chosen yet: the
    #: screen offers annual or per term, and POST /pay raises the invoice.
    can_choose_plan: bool = False
    #: The plan chosen at POST /pay. Null until then.
    plan: PricingPlan | None = None
    can_pay: bool = False
    can_activate: bool = False
    #: Whether this school is partway through onboarding and its console
    #: should be held read-only.
    #:
    #: False for a school that never came through the funnel at all - every
    #: school that existed before it was built, and any opened by hand. The
    #: stage of such a school reads as activated, which is the true answer to
    #: "where is this school between uploading a file and opening its
    #: workspace": open. Branch on this, not on the stage, and never on the
    #: absence of a record - this route does not 404.
    in_onboarding: bool = False

    @classmethod
    def from_snapshot(cls, snapshot: OnboardingSnapshot) -> OnboardingState:
        return cls(
            stage=snapshot.stage,
            classes=[DerivedClass.from_view(item) for item in snapshot.classes],
            teacher_count=snapshot.teacher_count,
            teachers_found=list(snapshot.teachers_found),
            teacher_details_found=[
                FoundTeacherResponse.from_view(item) for item in snapshot.teacher_details_found
            ],
            student_count=snapshot.student_count,
            delivery_warnings=list(snapshot.delivery_warnings),
            delivery_failures=[
                DeliveryFailure.from_view(item) for item in snapshot.delivery_failures
            ],
            imports=[ImportRecord.from_view(item) for item in snapshot.imports],
            teacher_invitations_sent=snapshot.teacher_invitations_sent,
            parent_requests_sent=snapshot.parent_requests_sent,
            rejected=[RejectedRow.from_view(item) for item in snapshot.rejected],
            class_merges=[ClassMergeProposal.from_view(item) for item in snapshot.class_merges],
            subject_spelling_questions=snapshot.subject_spelling_questions,
            invoice_id=snapshot.invoice_id,
            amount_due=snapshot.amount_due,
            currency=snapshot.currency,
            period_label=snapshot.period_label,
            can_confirm=snapshot.can_confirm,
            can_choose_plan=snapshot.can_choose_plan,
            plan=snapshot.plan,
            can_pay=snapshot.can_pay,
            can_activate=snapshot.can_activate,
            in_onboarding=snapshot.in_onboarding,
        )


class ClassCorrection(BaseModel):
    """One edit a school makes on the confirmation screen."""

    model_config = CAMEL_CONFIG

    normalised_name: Annotated[str, Field(min_length=1, max_length=255)]
    #: A new name merges this class into whatever it is renamed to, which is
    #: how a typo is corrected rather than by deleting and re-uploading.
    rename_to: Annotated[str | None, Field(default=None, max_length=255)] = None
    #: Dropping a class drops the rows in it. A school with a leavers' class
    #: in its file should not pay for it.
    drop: bool = False


class ClassCorrections(BaseModel):
    model_config = CAMEL_CONFIG

    corrections: Annotated[list[ClassCorrection], Field(min_length=1, max_length=200)]


class MergeDecision(BaseModel):
    """One answer to one proposal."""

    model_config = CAMEL_CONFIG

    key: Annotated[str, Field(min_length=1, max_length=255)]
    #: True folds the spellings into one class and moves their students into
    #: it. False says the school really does run these as separate classes,
    #: which is a legitimate answer and is remembered so it is not asked
    #: again.
    merge: bool
    #: Which name survives a merge. Defaults to the proposal's own.
    keep_name: Annotated[str | None, Field(default=None, max_length=255)] = None


class MergeDecisions(BaseModel):
    model_config = CAMEL_CONFIG

    decisions: Annotated[list[MergeDecision], Field(min_length=1, max_length=200)]


class AdditionQuoteRequest(BaseModel):
    model_config = CAMEL_CONFIG

    students: Annotated[int, Field(ge=0, le=5000)] = 0
    teachers: Annotated[int, Field(ge=0, le=500)] = 0


class AdditionQuote(CamelResponse):
    """What adding people costs, broken out the way an invoice is.

    It used to carry one ``amount`` with no description, so a client could not
    tell whether VAT was in it - and a screen that shows a rate, a VAT line
    and a total had to do the arithmetic itself, which is exactly what
    PricingResponse exists to prevent. The same four fields are here now, from
    the same pricing function, already rounded.
    """

    students: int
    teachers: int
    per_student_rate: Decimal
    amount: Decimal = Field(
        description=(
            "Equal to totalWithVat. Retained because it was the only total "
            "here, and it said nothing about VAT - prefer the named fields."
        )
    )
    total_before_vat: Decimal
    vat_rate: Decimal = Field(
        description=(
            "VAT as a percentage, not a fraction: Nigeria's 7.5% is sent as "
            '"7.50". Render it with a per-cent sign and do not multiply by 100.'
        ),
        examples=[Decimal("7.50")],
    )
    vat_amount: Decimal
    total_with_vat: Decimal
    currency: str
    #: Which term this price is for, written the way the rest of the product
    #: writes a school year: "Term 2 · 2026/2027". The year is in full, the
    #: same as a class's academicSession, so the two never disagree on screen.
    #: Null where the school has not configured its term dates, in which case
    #: there is no term to name and the screen should not invent one.
    applies_to: str | None = None
    #: What actually happens to this money, because nothing charges it yet.
    #: See ``billed`` on the quote route.
    billed: Literal["next_invoice"] = "next_invoice"
    #: Said plainly because a school asks: a teacher account is free.
    message: str


@router.get("", response_model=OnboardingState)
async def read_onboarding(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Where this school is, if it is anywhere.

    Reading does not start an onboarding. It used to: the helper this shared
    with the write routes creates a record when it finds none, so the first
    admin page load at a school that predates the funnel wrote a row saying
    that school was back at "uploading" - and every console reading the stage
    would then have held an established school read-only. A read that changes
    the answer to itself is the bug; this one only looks.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    # Left inline rather than moved to the service: tests/test_onboarding_read_
    # is_a_read.py reads this function's own source to confirm the read selects
    # for itself rather than calling the record-creating helper, and that it
    # makes no write of its own.
    record = await session.scalar(
        select(SchoolOnboarding).where(SchoolOnboarding.school_id == actor.school_id)
    )
    if record is None:
        return OnboardingState(
            stage=OnboardingStage.ACTIVATED,
            classes=[],
            teacher_count=0,
            student_count=0,
            rejected=[],
            in_onboarding=False,
        )
    service = build_onboarding_service(session)
    snapshot = await service.snapshot_for_record(record)
    state = OnboardingState.from_snapshot(snapshot).model_copy(
        update={"in_onboarding": record.stage is not OnboardingStage.ACTIVATED}
    )
    await session.commit()
    return state


@router.post("/imports", response_model=OnboardingState)
async def stage_import(
    principal: PrincipalDependency,
    session: DatabaseSession,
    kind: Annotated[Literal["teacher", "student"], Form()],
    file: Annotated[UploadFile, File()],
) -> OnboardingState:
    """Read a file and propose what is in it. Nothing is created here.

    Re-uploading replaces the previous file of the same kind, because a school
    correcting its spreadsheet and uploading again means the new one.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    if await service.already_running(actor.school_id):
        # A school that predates this funnel has no onboarding record, and the
        # helper below creates one when it finds none - so without this guard
        # an established school could start the funnel from scratch, confirm
        # its whole roster and be invoiced a second time for children it is
        # already paying for. The stage check underneath cannot catch it,
        # because a fresh record's stage is exactly the one it allows.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "school_already_active",
                "message": (
                    "This school is already running. Add people from the admin "
                    "console rather than through setup, so nobody is billed "
                    "twice for the same child."
                ),
            },
        )
    record = await service.get_or_create_record(actor.school_id)
    if record.stage is not OnboardingStage.UPLOADING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "onboarding_already_confirmed",
                "message": (
                    "This school's roster has already been confirmed. Add "
                    "people from the admin console instead."
                ),
            },
        )
    raw = await file.read()
    row_kind = OnboardingRowKind(kind)
    state = await service.replace_import(record, kind=row_kind, raw=raw, filename=file.filename)
    await session.commit()
    return OnboardingState.from_snapshot(state)


#: Stages in which a school may still rename, drop or merge a class.
#:
#: Lydia, 11 November: these stay open until something is activated. Confirm
#: creates the classes and lets the invoice be raised, but nothing is live and
#: nobody is billed until payment, and a school transferring money can sit in
#: awaiting_payment for days. Refusing a typo correction in that window made
#: the school wait for activation to fix a name - or worse, kept the typo.
#:
#: Not stage_import, which is a different thing: re-uploading a file after
#: Confirm rebuilds a list the school has already agreed to, and the classes
#: and people derived from the first one already exist.
EDITABLE_STAGES = (
    OnboardingStage.UPLOADING,
    OnboardingStage.CONFIRMED,
    OnboardingStage.AWAITING_PAYMENT,
)


@router.patch(
    "/classes",
    response_model=OnboardingState,
    responses={
        409: {
            "description": (
                "onboarding_already_activated; or invoice_already_raised: a drop "
                "after the invoice was raised (S76). Renames are still allowed."
            )
        }
    },
)
async def correct_derived_classes(
    payload: ClassCorrections,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Rename or drop a class Nevo derived, before anything is committed.

    This is what protects a school from a typo becoming a phantom class, and
    it protects better than refusing the row did, because the school is
    looking at the whole list when it decides.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    if record.stage not in EDITABLE_STAGES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "onboarding_already_activated",
                "message": (
                    "This school is running. Change classes in the admin "
                    "console, so nobody is billed twice for the same child."
                ),
            },
        )
    if record.invoice_id is not None and any(item.drop for item in payload.corrections):
        # S76: the invoice was raised on this headcount, and a drop would
        # change who is on the roster without changing what it bills.
        # Refused rather than re-invoiced: raising a different invoice is a
        # billing decision, not a side effect of an edit. Renames stay open.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invoice_already_raised",
                "message": (
                    "Your invoice has been raised for these classes, so a class "
                    "cannot be dropped now. You can still rename one."
                ),
            },
        )
    state = await service.apply_class_corrections(record, actor.school_id, payload.corrections)
    await session.commit()
    return OnboardingState.from_snapshot(state)


@router.post("/classes/merges", response_model=OnboardingState)
async def decide_class_merges(
    payload: MergeDecisions,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Settle the spellings that look like one class.

    A yes folds them together and moves their students into the kept name. A
    no says the school really does run them separately, which is a real answer
    and is remembered, so the same file is not questioned twice.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    if record.stage not in EDITABLE_STAGES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "onboarding_already_activated",
                "message": "The roster is confirmed. Merge classes in the admin console.",
            },
        )
    state = await service.apply_merge_decisions(record, actor.school_id, payload.decisions)
    await session.commit()
    return OnboardingState.from_snapshot(state)


@router.post("/confirm", response_model=OnboardingState)
async def confirm_and_price(
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Commit the derived classes and hold the people. Raises no invoice.

    Classes become rows here because a school needs to see its own structure
    while it decides to pay. People do not: an account that exists before
    payment is the hole this ticket closes. The invoice is raised by POST
    /pay once the school has chosen annual or per term (L69, S9).
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    rows = await service.list_rows(record.id)
    students = [row for row in rows if row.countable and row.kind is OnboardingRowKind.STUDENT]
    if record.stage is not OnboardingStage.UPLOADING:
        return OnboardingState.from_snapshot(await service.snapshot_for_record(record))
    if not students:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "nothing_to_confirm",
                "message": "Upload a student file before confirming. Nevo is priced per student.",
            },
        )
    # Refused here as well as reported in canConfirm, because the headcount
    # per class is what the invoice is built from: a school that confirms
    # while JSS 2A and JSS2A are still two classes pays for a phantom and its
    # teachers see half a roster. SCRUM-204.
    unresolved = _merge_proposals(_derived_classes(rows), record.class_merge_decisions or {})
    if unresolved:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "class_merges_unresolved",
                "message": (
                    "Some classes look like the same class written twice. "
                    "Settle those before confirming - the headcount per class "
                    "is what the invoice is built from."
                ),
                "keys": [proposal.key for proposal in unresolved],
            },
        )
    state = await service.confirm(record, actor.school_id)
    await session.commit()
    return OnboardingState.from_snapshot(state)


class PayRequest(BaseModel):
    """The plan the school chooses on the headcount-and-cost step."""

    model_config = CAMEL_CONFIG

    plan: PricingPlan


@router.post(
    "/pay",
    response_model=OnboardingState,
    responses={
        409: {
            "description": (
                "not_confirmed: confirm the roster first. "
                "plan_already_chosen: an invoice at another plan has been raised "
                "(detail.plan names it); it cannot be changed here."
            )
        }
    },
)
async def choose_plan_and_raise_invoice(
    payload: PayRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Raise the onboarding invoice at the chosen plan and wait for payment.

    S9, L69. Raises an invoice and nothing else: no card is charged and no
    payment is started. Calling it again with the same plan returns the same
    invoice, so a double click never raises two.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    school = await service.get_school(actor.school_id)
    assert school is not None
    if record.stage is OnboardingStage.AWAITING_PAYMENT or (
        record.stage is OnboardingStage.ACTIVATED and record.invoice_id is not None
    ):
        if school.pricing_plan is not payload.plan:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "plan_already_chosen",
                    "message": (
                        "The invoice has already been raised on another plan. "
                        "Contact Nevo to change it."
                    ),
                    "plan": school.pricing_plan.value,
                },
            )
        return OnboardingState.from_snapshot(await service.snapshot_for_record(record))
    if record.stage is not OnboardingStage.CONFIRMED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "not_confirmed",
                "message": "Confirm the classes and headcount before choosing a plan.",
            },
        )
    state = await service.choose_plan(record, school, payload.plan)
    await session.commit()
    return OnboardingState.from_snapshot(state)


@router.post("/activate", response_model=OnboardingState)
async def activate(
    principal: PrincipalDependency,
    session: DatabaseSession,
    request: Request,
) -> OnboardingState:
    """Create the accounts, once the invoice is paid and not before.

    Refused here rather than by hiding the button, because a hidden button is
    not a gate: this is the line between a school that has paid and one that
    has not.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    if record.stage is OnboardingStage.ACTIVATED:
        return OnboardingState.from_snapshot(await service.snapshot_for_record(record))
    invoice = await service.get_invoice(record)
    if invoice is None or invoice.status is not InvoiceStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "payment_outstanding",
                "message": (
                    "Nothing has been sent to your teachers or parents yet. "
                    "Once this invoice is paid, accounts are created and the "
                    "invitations go out."
                ),
                "invoiceId": str(invoice.id) if invoice else None,
            },
        )
    school = await service.get_school(actor.school_id)
    assert school is not None
    from nevo.notifications.email import ResendEmailDelivery

    mailer = getattr(request.app.state, "email_delivery", None)
    if not isinstance(mailer, ResendEmailDelivery) or not mailer.configured:
        raise HTTPException(503, detail={"code": "email_provider_not_configured"})
    consent_service = getattr(request.app.state, "consent_service", None)
    if consent_service is None:
        raise HTTPException(503, detail={"code": "consent_service_unavailable"})
    # Asked once for the whole import rather than per row: one invoice state
    # covers every child in the upload.
    may_start = await covered_by_a_current_invoice(session, school.id)
    batch = await service.activate_accounts(school, record, actor.id, may_start=may_start)
    await session.commit()

    from nevo.api.product_auth import _send_invitation
    from nevo.consent.service import DEFAULT_REQUESTED_CONSENT
    from nevo.domain.consent.entities import ConsentActor
    from nevo.domain.consent.vocabulary import ParentContactMethod

    failures: list[dict[str, str]] = []
    invitations_sent = 0
    for invitation, token in batch.teacher_invites:
        try:
            await _send_invitation(mailer, invitation, token, school.name)
            invitations_sent += 1
        except Exception:
            logger.exception("Could not deliver teacher invitation %s", invitation.id)
            failures.append(
                {
                    "kind": "teacher_invitation",
                    "userId": str(invitation.id),
                    "name": " ".join(
                        part for part in (invitation.first_name, invitation.last_name) if part
                    ),
                }
            )
    requests_sent = 0
    for student_id, student_name, parent_name, parent_contact in batch.parent_requests:
        try:
            await consent_service.request_parent_consent(
                ConsentActor(user_id=actor.id, school_id=school.id),
                student_id=student_id,
                parent_name=parent_name,
                parent_contact=parent_contact,
                contact_method=ParentContactMethod.EMAIL,
                consent_types=DEFAULT_REQUESTED_CONSENT,
            )
            requests_sent += 1
        except Exception:
            logger.exception("Could not queue parent consent for student %s", student_id)
            failures.append(
                {"kind": "parent_request", "userId": str(student_id), "name": student_name}
            )
    # Kept on the record, not only in this response, so the school can read
    # what did not go out after the activation screen is gone. S53.
    state = await service.record_delivery_outcome(
        actor.school_id,
        failures=failures,
        invitations_sent=invitations_sent,
        requests_sent=requests_sent,
    )
    await session.commit()
    await _send_workspace_ready(
        mailer,
        to=actor.email,
        admin_name=actor.first_name,
        school_name=school.name,
        invitations_sent=invitations_sent,
        requests_sent=requests_sent,
        failed=len(failures),
    )
    return OnboardingState.from_snapshot(state)


async def _send_workspace_ready(
    mailer: Any,
    *,
    to: str | None,
    admin_name: str | None,
    school_name: str,
    invitations_sent: int,
    requests_sent: int,
    failed: int,
) -> None:
    """S98 (AO-004): "Your workspace is ready", to the admin who activated.

    Never the activation's failure: the accounts exist whatever the email does.
    """

    from nevo.notifications.branding import render_email

    if not to:
        return
    greeting = f"Hello {admin_name}," if admin_name else "Hello,"
    lines = [
        f"{school_name}'s Nevo workspace is ready.",
        f"Invitations sent to teachers: {invitations_sent}.",
        f"Consent requests sent to parents: {requests_sent}.",
    ]
    if failed:
        lines.append(
            f"{failed} could not be sent. The console lists them so you can send them again."
        )
    link = f"{mailer.frontend_base_url.rstrip('/')}/admin"
    try:
        await mailer.send(
            to=to,
            subject=f"{school_name}'s Nevo workspace is ready",
            text="\n\n".join([greeting, *lines, f"Open your console: {link}"]),
            html=render_email(
                heading="Your workspace is ready",
                preheader=lines[0],
                paragraphs=[greeting, *lines],
                cta=("Open my console", link),
            ),
        )
    except Exception:
        logger.exception("Could not send the workspace-ready email for %s", school_name)


@router.post("/additions/quote", response_model=AdditionQuote)
async def quote_addition(
    payload: AdditionQuoteRequest,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> AdditionQuote:
    """What adding people mid-term costs, before anybody confirms it.

    A school asks this before it asks for the people, and the answer for a
    teacher is nothing at all.

    Advisory, and deliberately so. Nothing here charges anything and no other
    route does either: enrolling a student has no billing side effect at all.
    What happens is that the next scheduled invoice counts active students and
    prices the term off that head count, so an addition reaches a school as a
    bigger next invoice rather than as a charge of its own. ``billed`` says so
    in the response, because a screen with a "charge now" button on this would
    be promising something the backend never does.

    The figure is also not prorated. It is the full per-student rate, so it is
    what that student costs for a whole term, not the remainder of this one.
    """

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    quote, term = await service.quote_addition(actor.school_id, students=payload.students)
    teacher_note = (
        f"{payload.teachers} teacher accounts are free."
        if payload.teachers
        else "Teachers are free."
    )
    return AdditionQuote(
        students=payload.students,
        teachers=payload.teachers,
        per_student_rate=quote.per_student_rate,
        amount=quote.total_with_vat,
        total_before_vat=quote.total_before_vat,
        vat_rate=quote.vat_rate,
        vat_amount=quote.vat_amount,
        total_with_vat=quote.total_with_vat,
        currency=quote.currency.value,
        applies_to=term,
        message=(
            f"{payload.students} students at {quote.per_student_rate} each, "
            f"{quote.total_with_vat} including VAT, on your next invoice. "
            f"{teacher_note}"
        ),
    )


class StagedRowEdit(BaseModel):
    """S98 (AO-033): the corrected values for one line of the file.

    Only the columns sent change. Keys are the template's columns
    (first_name, class, admission_number, email, ...).
    """

    values: dict[str, str] = Field(min_length=1)


@router.patch(
    "/rows/{kind}/{row_number}",
    response_model=OnboardingState,
    responses={
        404: {"description": "row_not_found"},
        409: {"description": "onboarding_already_confirmed"},
    },
)
async def edit_staged_row(
    kind: Literal["teacher", "student"],
    row_number: int,
    payload: StagedRowEdit,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """Correct one line of an uploaded file in place, before Confirm.

    The row is checked again exactly as an upload checks it, so a fixed row
    stops being refused and a newly broken one is refused with its reason.
    After Confirm the people are counted and priced, so a change goes through
    the admin console instead.
    """

    from nevo.domain.accounts.classes import normalise_class_name, parse_class_name
    from nevo.onboarding.service import (
        _reject_duplicate_admission_numbers,
        _reject_incomplete,
        _required,
    )

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    if record.stage is not OnboardingStage.UPLOADING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "onboarding_already_confirmed",
                "message": "The roster is confirmed. Change people in the admin console.",
            },
        )
    row_kind = OnboardingRowKind(kind)
    rows = await service.list_rows(record.id)
    row = next(
        (item for item in rows if item.kind is row_kind and item.row_number == row_number), None
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "row_not_found"})
    values = {**(row.values or {})}
    for key, value in payload.values.items():
        values[_column(key)] = (value or "").strip()
    row.values = values
    class_name = str(values.get("class") or "")
    row.class_name = parse_class_name(class_name).name if class_name else None
    row.normalised_class_name = normalise_class_name(class_name) if class_name else None
    row.class_id = None
    # Every row of this kind is checked again: fixing one duplicate
    # admission number can free the row it collided with.
    same_kind = [item for item in rows if item.kind is row_kind]
    for item in same_kind:
        item.rejected = False
        item.rejection_field = item.rejection_value = item.rejection_reason = None
        _reject_incomplete(
            item,
            {key: str(value) for key, value in (item.values or {}).items()},
            _required(row_kind),
        )
    _reject_duplicate_admission_numbers(same_kind)
    await session.flush()
    state = await service.snapshot_for_record(record)
    await session.commit()
    return OnboardingState.from_snapshot(state)


@router.delete(
    "/classes/merges/{key}",
    response_model=OnboardingState,
    responses={
        404: {"description": "merge_not_decided"},
        409: {"description": "onboarding_already_confirmed"},
    },
)
async def reopen_class_merge(
    key: str,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> OnboardingState:
    """S98 (AO-033): take back a merge answer, so Nevo asks again.

    A "separate" answer is forgotten. A "merged" one puts each row's class
    back as the file spelled it. Before Confirm only: after it the classes
    exist and are merged in the admin console.
    """

    from nevo.domain.accounts.classes import (
        class_merge_key,
        normalise_class_name,
        parse_class_name,
    )

    actor = await require_school_actor(session, principal, roles=ADMIN_ROLES)
    service = build_onboarding_service(session)
    record = await service.get_or_create_record(actor.school_id)
    if record.stage is not OnboardingStage.UPLOADING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "onboarding_already_confirmed",
                "message": "The roster is confirmed. Merge classes in the admin console.",
            },
        )
    decided = dict(record.class_merge_decisions or {})
    answer = decided.pop(key, None)
    if answer is None:
        raise HTTPException(status_code=404, detail={"code": "merge_not_decided"})
    if answer == "merged":
        for row in await service.list_rows(record.id):
            original = str((row.values or {}).get("class") or "")
            if not original or class_merge_key(normalise_class_name(original)) != key:
                continue
            row.class_name = parse_class_name(original).name
            row.normalised_class_name = normalise_class_name(original)
            row.class_id = None
    record.class_merge_decisions = decided
    await session.flush()
    state = await service.snapshot_for_record(record)
    await session.commit()
    return OnboardingState.from_snapshot(state)
