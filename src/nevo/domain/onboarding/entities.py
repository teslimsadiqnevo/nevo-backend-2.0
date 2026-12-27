"""View objects the onboarding service hands back to its router.

Plain data, with no SQLAlchemy and no FastAPI in it, so the service and
repository can be exercised without either. The router turns these into its
own camelCase response models (``OnboardingState`` and its neighbours in
``nevo.api.onboarding``), the same way ``ConsentRecordResponse.from_record``
turns a ``ConsentRecordView`` into a response in ``nevo.api.consent``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from nevo.domain.billing.vocabulary import PricingPlan
from nevo.domain.onboarding.vocabulary import OnboardingRowKind, OnboardingStage


@dataclass(slots=True)
class RejectedRowView:
    """Why one line of the file cannot be used, in terms of that line."""

    row_number: int
    field: str
    value: str
    reason: str
    kind: OnboardingRowKind


@dataclass(slots=True)
class DerivedClassView:
    """A class Nevo found in the file, with what it found in it."""

    name: str
    normalised_name: str
    year_group: str | None
    section: str | None
    student_count: int
    teacher_count: int
    subjects: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MergeCandidateView:
    """One of the several spellings a single class arrived under."""

    name: str
    normalised_name: str
    student_count: int
    teacher_count: int


@dataclass(slots=True)
class ClassMergeProposalView:
    """Several spellings of what looks like one class, for a person to settle."""

    key: str
    proposed_name: str
    candidates: list[MergeCandidateView]
    student_count: int
    reason: str


@dataclass(slots=True)
class FoundTeacherView:
    name: str
    email: str | None
    classes: list[str]


@dataclass(slots=True)
class DeliveryFailureView:
    """One invitation or consent request activation could not send. S53."""

    #: "teacher_invitation" or "parent_request".
    kind: str
    user_id: UUID
    name: str


@dataclass(slots=True)
class ImportRecordView:
    """The last file of one kind a school uploaded. L23."""

    #: "teacher" or "student".
    kind: str
    file_name: str
    row_count: int
    uploaded_at: datetime


@dataclass(slots=True)
class OnboardingSnapshot:
    """Everything the onboarding screens render, in one read."""

    stage: OnboardingStage
    classes: list[DerivedClassView]
    teacher_count: int
    teachers_found: list[str]
    teacher_details_found: list[FoundTeacherView]
    student_count: int
    delivery_warnings: list[str]
    delivery_failures: list[DeliveryFailureView]
    imports: list[ImportRecordView]
    teacher_invitations_sent: int | None
    parent_requests_sent: int | None
    rejected: list[RejectedRowView]
    class_merges: list[ClassMergeProposalView]
    invoice_id: UUID | None
    amount_due: Decimal | None
    currency: str | None
    period_label: str | None
    can_confirm: bool
    can_choose_plan: bool
    can_pay: bool
    can_activate: bool
    subject_spelling_questions: int = 0
    plan: PricingPlan | None = None
    in_onboarding: bool = False
