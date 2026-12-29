"""SQLAlchemy persistence for onboarding, behind ``OnboardingService``.

Constructed with the same per-request ``AsyncSession`` the router's
``DatabaseSession`` dependency already carries (see
``nevo.onboarding.wiring.build_onboarding_service``), not a sessionmaker that
opens one session per call: onboarding's routes read and mutate the record
several times and commit once at the end, exactly as they did as a single
router function, and opening a fresh session per repository method would
split that into several transactions and change what a half-failed request
leaves behind. That is a deliberate difference from
``nevo.exports.repositories`` / ``nevo.permissions.repositories``, which own
a sessionmaker because each of their calls is its own transaction.

``_commit_classes``, ``_create_person`` and the handful of other helpers kept
at module scope (rather than as methods) are unchanged from
``nevo.api.onboarding`` - several tests import them by name from that module
or call ``inspect.getsource`` on them directly (``tests/test_a_renamed_class_
does_not_split.py``, ``tests/test_one_activation_rule_for_every_route.py``,
``tests/test_roster_import_existing_student.py``), so their bodies, names and
calling convention (a bare ``session`` argument, duck-typed in those tests)
had to move verbatim.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.billing.address import address_at_issue
from nevo.compliance.documents import ACCEPTABLE_USE, SCHOOL_TERMS, notice_version
from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.billing import Invoice, PaymentTransaction
from nevo.db.models.onboarding import OnboardingRow, SchoolOnboarding
from nevo.db.models.product import SchoolAgreement, SchoolInvitation
from nevo.db.models.subject import ClassSubject, SubjectSpellingQuestion, TeacherSubject
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.accounts.classes import (
    class_merge_key,
    normalise_class_name,
    parse_class_name,
    school_academic_session,
)
from nevo.domain.accounts.vocabulary import AuthMethod, UserRole, UserStatus
from nevo.domain.billing.entities import PerStudentQuote
from nevo.domain.billing.vocabulary import (
    InvoiceStatus,
    PaymentTransactionStatus,
    PricingPlan,
)
from nevo.domain.onboarding.entities import OnboardingSnapshot
from nevo.domain.onboarding.vocabulary import OnboardingRowKind, OnboardingStage
from nevo.domain.subjects.vocabulary import SpellingAnswer
from nevo.domain.teacher_assignments.vocabulary import (
    TeacherAssignmentRole,
    TeacherAssignmentSource,
)
from nevo.onboarding.service import (
    _current_term_label,
    _derived_classes,
    _parse_date,
    _quote,
    _state,
)
from nevo.subjects.resolution import ensure
from nevo.subjects.teacher_import import merge_rows


@dataclass(slots=True)
class ActivationBatch:
    """What activation created, still waiting to be told whether it sent.

    Carried back to the router rather than sent from in here, because sending
    a teacher invitation and queuing a parent consent request both call other
    app-level singletons (the mailer, the consent service) that live on
    ``request.app.state`` - not something a repository reaches for.
    """

    teacher_invites: list[tuple[SchoolInvitation, str]]
    parent_requests: list[tuple[UUID, str, str, str]]


class SqlAlchemyOnboardingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- record lookups --

    async def find(self, school_id: UUID | None) -> SchoolOnboarding | None:
        return await self._session.scalar(
            select(SchoolOnboarding).where(SchoolOnboarding.school_id == school_id)
        )

    async def get_or_create(self, school_id: UUID | None) -> SchoolOnboarding:
        return await _onboarding(self._session, school_id)

    async def already_running(self, school_id: UUID | None) -> bool:
        return await _already_running(self._session, school_id)

    async def list_rows(self, onboarding_id: UUID) -> list[OnboardingRow]:
        return await _rows(self._session, onboarding_id)

    async def get_invoice(self, record: SchoolOnboarding) -> Invoice | None:
        return await _invoice(self._session, record)

    async def get_school(self, school_id: UUID | None) -> School | None:
        return await self._session.get(School, school_id)

    async def snapshot_for(self, record: SchoolOnboarding) -> OnboardingSnapshot:
        return await _snapshot_for(self._session, record)

    # -- imports --

    async def replace_import(
        self,
        record: SchoolOnboarding,
        *,
        kind: OnboardingRowKind,
        rows: list[OnboardingRow],
        filename: str | None,
    ) -> OnboardingSnapshot:
        for existing in await _rows(self._session, record.id):
            if existing.kind is kind:
                await self._session.delete(existing)
        for row in rows:
            row.onboarding_id = record.id
            self._session.add(row)
        # Reassigned rather than mutated: a change inside a JSONB dict is not
        # tracked. L23: the file's name and how many rows it held.
        record.imports = {
            **(record.imports or {}),
            kind.value: {
                "fileName": (filename or "")[:255],
                "rowCount": len(rows),
                "uploadedAt": datetime.now(UTC).isoformat(),
            },
        }
        await self._session.flush()
        return await _snapshot_for(self._session, record)

    # -- classes --

    async def apply_class_corrections(
        self,
        record: SchoolOnboarding,
        school_id: UUID | None,
        corrections,
    ) -> OnboardingSnapshot:
        rows = await _rows(self._session, record.id)
        for correction in corrections:
            wanted = normalise_class_name(correction.normalised_name)
            for row in rows:
                if row.normalised_class_name != wanted:
                    continue
                if correction.drop:
                    row.excluded = True
                elif correction.rename_to:
                    row.class_name = parse_class_name(correction.rename_to).name
                    row.normalised_class_name = normalise_class_name(correction.rename_to)
        await _follow_pinned_classes(self._session, school_id, rows)
        await self._session.flush()
        return await _snapshot_for(self._session, record)

    async def apply_merge_decisions(
        self,
        record: SchoolOnboarding,
        school_id: UUID | None,
        decisions,
        proposals,
    ) -> OnboardingSnapshot:
        rows = await _rows(self._session, record.id)
        decided = dict(record.class_merge_decisions or {})
        for decision in decisions:
            proposal = proposals[decision.key]
            if not decision.merge:
                decided[decision.key] = "separate"
                continue
            keep = decision.keep_name or proposal.proposed_name
            parsed = parse_class_name(keep)
            wanted = normalise_class_name(keep)
            for row in rows:
                if class_merge_key(row.normalised_class_name or "") != decision.key:
                    continue
                row.class_name = parsed.name
                row.normalised_class_name = wanted
            decided[decision.key] = "merged"
        # Reassigned rather than mutated: SQLAlchemy does not track a change
        # made inside a JSONB dict, so a mutated one is silently not saved.
        record.class_merge_decisions = decided
        await _follow_pinned_classes(self._session, school_id, rows)
        await self._session.flush()
        return await _snapshot_for(self._session, record)

    # -- confirm / pay --

    async def confirm(self, record: SchoolOnboarding, school_id: UUID | None) -> OnboardingSnapshot:
        school = await self._session.get(School, school_id)
        assert school is not None
        session_label = school_academic_session(school.academic_config, datetime.now(UTC).date())
        rows = await _rows(self._session, record.id)
        await _commit_classes(self._session, school, rows, session_label)
        # No invoice here: the school chooses its plan on the next step, and
        # POST /pay raises the invoice at that plan (L69, S9).
        record.confirmed_at = datetime.now(UTC)
        record.stage = OnboardingStage.CONFIRMED
        await self._session.flush()
        return await _snapshot_for(self._session, record)

    async def choose_plan(
        self,
        record: SchoolOnboarding,
        school: School,
        plan: PricingPlan,
    ) -> OnboardingSnapshot:
        rows = await _rows(self._session, record.id)
        students = [row for row in rows if row.countable and row.kind is OnboardingRowKind.STUDENT]
        school.pricing_plan = plan
        quote = _quote(school, len(students))
        session_label = school_academic_session(school.academic_config, datetime.now(UTC).date())
        term = _current_term_label(school) if plan is PricingPlan.PER_TERM else None
        invoice_number = f"NEVO-ONB-{secrets.token_hex(4).upper()}"
        invoice = Invoice(
            invoice_number=invoice_number,
            school_id=school.id,
            issued_at=date.today(),
            amount=quote.total_with_vat,
            status=InvoiceStatus.PENDING,
            due_at=date.today() + timedelta(days=14),
            pdf_url=f"/api/billing/invoices/{school.id}/{invoice_number}.pdf",
            school_name_at_issue=school.name,
            billing_address_at_issue=await address_at_issue(
                self._session, school.billing_contact_id
            ),
            student_count=quote.student_count,
            per_student_rate=quote.per_student_rate,
            total_before_vat=quote.total_before_vat,
            vat_amount=quote.vat_amount,
            vat_rate=quote.vat_rate,
            period_label=f"Onboarding, {term or session_label}",
        )
        self._session.add(invoice)
        await self._session.flush()
        record.invoice_id = invoice.id
        record.stage = OnboardingStage.AWAITING_PAYMENT
        await self._session.flush()
        return await _snapshot_for(self._session, record)

    # -- activate --

    async def activate_accounts(
        self,
        school: School,
        record: SchoolOnboarding,
        actor_id: UUID,
        *,
        may_start: bool,
    ) -> ActivationBatch:
        rows = await _rows(self._session, record.id)
        session_label = school_academic_session(school.academic_config, datetime.now(UTC).date())
        classes = await _commit_classes(self._session, school, rows, session_label)
        teacher_invites: list[tuple[SchoolInvitation, str]] = []
        invited_teacher_ids: set[UUID] = set()
        parent_requests: list[tuple[UUID, str, str, str]] = []
        for row in rows:
            if not row.countable:
                continue
            person = await _create_person(
                self._session, school, row, classes, may_start=may_start, added_by=actor_id
            )
            if person is None:
                continue
            if (
                person.role is UserRole.TEACHER
                and person.status is UserStatus.INVITED
                and person.id not in invited_teacher_ids
            ):
                invited_teacher_ids.add(person.id)
                existing = await self._session.get(SchoolInvitation, person.id)
                if existing is None:
                    token = secrets.token_urlsafe(32)
                    invitation = SchoolInvitation(
                        id=person.id,
                        school_id=school.id,
                        role="teacher",
                        first_name=person.first_name,
                        last_name=person.last_name,
                        email=person.email,
                        token_digest=hashlib.sha256(token.encode()).hexdigest(),
                        expires_at=datetime.now(UTC) + timedelta(days=14),
                        created_by_id=actor_id,
                    )
                    self._session.add(invitation)
                    teacher_invites.append((invitation, token))
            else:
                values = row.values or {}
                contact = str(values.get("guardian_email") or "").strip()
                if contact:
                    parent_requests.append(
                        (
                            person.id,
                            _full_name(person),
                            " ".join(
                                part
                                for part in (
                                    str(values.get("guardian_first_name") or "").strip(),
                                    str(values.get("guardian_last_name") or "").strip(),
                                )
                                if part
                            ),
                            contact,
                        )
                    )
        await self._session.flush()
        # Subjects after the accounts exist, because a teacher's subject list
        # hangs off their user row. Merged on email across every row that
        # carried it, so a school that wrote one row per subject gets one
        # teacher with several and not several teachers with one each.
        # SCRUM-194.
        await _attach_teacher_subjects(self._session, school, rows, classes)
        # The setup invoice was raised on these children before they had
        # accounts. Everyone on the roster now is named on it, so none is
        # billed again as an addition.
        if record.invoice_id is not None:
            invoice = await self._session.get(Invoice, record.invoice_id)
            if invoice is not None:
                invoice.billed_student_ids = [
                    str(student_id)
                    for student_id in await self._session.scalars(
                        select(User.id).where(
                            User.school_id == school.id, User.role == UserRole.STUDENT
                        )
                    )
                ]
        await self._keep_agreements(school.id, record.invoice_id, actor_id)
        record.activated_at = datetime.now(UTC)
        record.stage = OnboardingStage.ACTIVATED
        await self._session.flush()
        return ActivationBatch(teacher_invites=teacher_invites, parent_requests=parent_requests)

    async def _keep_agreements(
        self, school_id: UUID, invoice_id: UUID | None, actor_id: UUID
    ) -> None:
        """What paying agreed to: which version, when it was paid and by whom (S201).

        The data sharing agreement has its own step and its own record. A bank
        transfer names nobody, so the administrator who activates stands for it.
        """

        payment = await self._session.scalar(
            select(PaymentTransaction)
            .where(
                PaymentTransaction.invoice_id == invoice_id,
                PaymentTransaction.status == PaymentTransactionStatus.SUCCESS,
            )
            .order_by(PaymentTransaction.paid_at.desc())
            .limit(1)
        )
        invoice = await self._session.get(Invoice, invoice_id) if invoice_id else None
        payer = payment.initiated_by_user_id if payment else None
        paid_at = (payment.paid_at if payment else None) or (invoice.paid_at if invoice else None)
        for document in (SCHOOL_TERMS, ACCEPTABLE_USE):
            await self._session.execute(
                insert(SchoolAgreement)
                .values(
                    school_id=school_id,
                    document=document.key,
                    version=notice_version(),
                    accepted_by_user_id=payer or actor_id,
                    accepted_at=paid_at or datetime.now(UTC),
                )
                .on_conflict_do_nothing()
            )

    async def record_delivery_outcome(
        self,
        school_id: UUID | None,
        *,
        failures: list[dict[str, str]],
        invitations_sent: int,
        requests_sent: int,
    ) -> OnboardingSnapshot:
        # Kept on the record, not only in the response, so the school can
        # read what did not go out after the activation screen is gone. S53.
        record = await _onboarding(self._session, school_id)
        record.delivery_failures = failures
        record.teacher_invitations_sent = invitations_sent
        record.parent_requests_sent = requests_sent
        await self._session.flush()
        return await _snapshot_for(self._session, record)


async def _already_running(session: AsyncSession, school_id: UUID | None) -> bool:
    """Whether this school has children learning already.

    The one signal that separates a school partway through setup from one that
    has been open for months: during the funnel nobody is active until
    activation, and after it everybody is.
    """

    active = await session.scalar(
        select(func.count(User.id)).where(
            User.school_id == school_id,
            User.role == UserRole.STUDENT,
            User.status == UserStatus.ACTIVE,
        )
    )
    return bool(active)


async def _onboarding(session: AsyncSession, school_id: UUID | None) -> SchoolOnboarding:
    record = await session.scalar(
        select(SchoolOnboarding).where(SchoolOnboarding.school_id == school_id)
    )
    if record is None:
        record = SchoolOnboarding(school_id=school_id)
        session.add(record)
        await session.flush()
    return record


async def _rows(session: AsyncSession, onboarding_id: UUID) -> list[OnboardingRow]:
    rows = await session.scalars(
        select(OnboardingRow)
        .where(OnboardingRow.onboarding_id == onboarding_id)
        .order_by(OnboardingRow.kind, OnboardingRow.row_number)
    )
    return list(rows)


async def _invoice(session: AsyncSession, record: SchoolOnboarding) -> Invoice | None:
    if record.invoice_id is None:
        return None
    return await session.get(Invoice, record.invoice_id)


async def _snapshot_for(session: AsyncSession, record: SchoolOnboarding) -> OnboardingSnapshot:
    state = _state(record, await _rows(session, record.id), await _invoice(session, record))
    questions = int(
        await session.scalar(
            select(func.count(SubjectSpellingQuestion.id)).where(
                SubjectSpellingQuestion.school_id == record.school_id,
                SubjectSpellingQuestion.answer == SpellingAnswer.UNANSWERED,
            )
        )
        or 0
    )
    plan = None
    if record.invoice_id is not None:
        school = await session.get(School, record.school_id)
        plan = school.pricing_plan if school is not None else None
    return replace(state, subject_spelling_questions=questions, plan=plan)


async def _follow_pinned_classes(
    session: AsyncSession, school_id: UUID | None, rows: list[OnboardingRow]
) -> None:
    """Carry an edit made after Confirm through to the classes Confirm made.

    S34. Since T18 a row keeps its class by id, so a rename after Confirm no
    longer splits a class - but it also never reached the class: the live
    class kept its old name. A drop left an empty class on the school, and a
    merge left the children in the class they were merged out of. Before
    activation nobody is enrolled or assigned, so the classes can follow.

    Per name the rows now carry: an existing class of that name takes them
    (a merge), otherwise the class they were in is renamed. A class no
    counted row points at any more is archived.
    """

    pinned = [row for row in rows if getattr(row, "class_id", None) is not None]
    if not pinned:
        return
    before = {row.class_id for row in pinned}
    classes = {
        item.id: item for item in await session.scalars(select(Class).where(Class.id.in_(before)))
    }
    groups: dict[str, list[OnboardingRow]] = {}
    for row in pinned:
        if row.countable and row.normalised_class_name:
            groups.setdefault(row.normalised_class_name, []).append(row)
    for key, members in groups.items():
        held = [
            classes[row.class_id]
            for row in members
            if row.class_id is not None and row.class_id in classes
        ]
        if not held:
            continue
        target = await session.scalar(
            select(Class).where(
                Class.school_id == school_id,
                Class.academic_session == held[0].academic_session,
                Class.normalised_name == key,
                Class.archived_at.is_(None),
            )
        )
        if target is None:
            # The class most of these rows are in takes the new name.
            target = max(held, key=lambda item: sum(1 for c in held if c.id == item.id))
            parsed = parse_class_name(members[0].class_name or key)
            target.name = parsed.name
            target.year_group = parsed.year_group
            target.section = parsed.section
            await session.flush()
        for row in members:
            row.class_id = target.id
    still = {row.class_id for row in rows if row.countable and row.class_id is not None}
    now = datetime.now(UTC)
    for class_id in before - still:
        if class_id is None:
            continue
        held_class = classes.get(class_id)
        if held_class is not None and held_class.archived_at is None:
            held_class.archived_at = now
    await session.flush()


async def _commit_classes(
    session: AsyncSession,
    school: School,
    rows: list[OnboardingRow],
    session_label: str,
) -> dict[str, Class]:
    """Create the derived classes the school kept, and find the ones it has."""

    existing = {
        item.normalised_name: item
        for item in await session.scalars(
            select(Class).where(
                Class.school_id == school.id,
                Class.academic_session == session_label,
                Class.archived_at.is_(None),
            )
        )
    }
    # Classes these rows are already attached to. Looked up by id, so a class
    # the school has since renamed is still found - which is the whole point.
    # Without this, the folded name from the file no longer matched anything,
    # a second class was created under the old spelling, and the rest of the
    # roster landed in it: one class silently split in two. T18, 20 November.
    pinned: dict[str, Class] = {}
    for source in rows:
        if getattr(source, "class_id", None) is None or not source.normalised_class_name:
            continue
        held = await session.get(Class, source.class_id)
        if held is not None and held.archived_at is None:
            pinned[source.normalised_class_name] = held
    for derived in _derived_classes(rows):
        if derived.normalised_name in existing or derived.normalised_name in pinned:
            continue
        row = Class(
            school_id=school.id,
            name=derived.name,
            year_group=derived.year_group,
            section=derived.section,
            academic_session=session_label,
            class_code=secrets.token_hex(3).upper(),
            source="import",
        )
        session.add(row)
        await session.flush()
        existing[derived.normalised_name] = row
    # Pin every row to the class it resolved to, now, while the folded name
    # still matches. After this the attachment survives a rename: the name is
    # what a school changes, and keying on it split a class in two when they
    # did. Rows already pinned are left alone, so re-running this never moves
    # a child from the class they are in. T18, 20 November.
    for source in rows:
        if not source.countable or getattr(source, "class_id", None) is not None:
            continue
        resolved = existing.get(source.normalised_class_name or "")
        if resolved is not None:
            source.class_id = resolved.id
    await session.flush()
    # A renamed class answers to its old folded name here, because that is
    # the key the rows were read under.
    return {**existing, **pinned}


def _full_name(person: User) -> str:
    return " ".join(part for part in (person.first_name, person.last_name) if part)


async def _attach_teacher_subjects(
    session: AsyncSession,
    school: School,
    rows: list[OnboardingRow],
    classes: dict[str, Class],
) -> None:
    """Derive subjects and assignments from the teacher file. SCRUM-203.

    Three things fall out of one pass, and none of them is typed by a school:

    The teacher's own subject list, which is what that person teaches. Each
    class's subject list, which is every subject taught to that class - this
    closes the hole where a derived class arrived with no subjects at all,
    leaving its teachers unassignable and its students with no subjects. And
    the assignment itself, which is a teacher, a subject and a class.

    Merged on email and never on name: two teachers both called Mrs Bello with
    different addresses are two teachers, and fusing them would file one
    person's classes under the other with nothing to show it happened.
    """

    teacher_rows = [
        (row.row_number, {str(k): str(v) for k, v in (row.values or {}).items()})
        for row in rows
        if row.countable and row.kind is OnboardingRowKind.TEACHER
    ]
    if not teacher_rows:
        return
    now = datetime.now(UTC)
    for merged in merge_rows(teacher_rows):
        teacher = await session.scalar(
            select(User).where(
                User.school_id == school.id,
                func.lower(User.email) == merged.email,
            )
        )
        if teacher is None:
            continue
        for assignment in merged.assignments:
            subject = await ensure(session, school_id=school.id, typed=assignment.subject)
            await _hold(
                session,
                TeacherSubject,
                teacher_id=teacher.id,
                school_subject_id=subject.id,
            )
            school_class = classes.get(normalise_class_name(assignment.class_name))
            if school_class is None:
                # A class named in the teacher file that the student file never
                # mentioned. The teacher keeps the subject; there is no class to
                # attach it to, and inventing one would put a class on the
                # invoice that has no children in it.
                continue
            await _hold(
                session, ClassSubject, class_id=school_class.id, school_subject_id=subject.id
            )
            existing = await session.scalar(
                select(TeacherClassAssignment.id).where(
                    TeacherClassAssignment.teacher_id == teacher.id,
                    TeacherClassAssignment.class_id == school_class.id,
                    TeacherClassAssignment.school_subject_id == subject.id,
                    TeacherClassAssignment.removed_at.is_(None),
                )
            )
            if existing is None:
                session.add(
                    TeacherClassAssignment(
                        school_id=school.id,
                        teacher_id=teacher.id,
                        class_id=school_class.id,
                        school_subject_id=subject.id,
                        # Not primary. One class may have only one primary
                        # teacher, and the roster describes who teaches which
                        # subject rather than who holds the form - so every
                        # derived assignment being primary would refuse the
                        # second subject teacher of every class.
                        role=TeacherAssignmentRole.CO_TEACHER,
                        source=TeacherAssignmentSource.ROSTER_SYNC,
                        assigned_at=now,
                    )
                )
    await session.flush()


async def _hold(
    session: AsyncSession,
    model: type[ClassSubject] | type[TeacherSubject],
    **keys: object,
) -> None:
    """Add a join row unless it is already there."""

    columns = [getattr(model, name) == value for name, value in keys.items()]
    found = await session.scalar(select(model.id).where(*columns))
    if found is None:
        session.add(model(**keys))


async def _create_person(
    session: AsyncSession,
    school: School,
    row: OnboardingRow,
    classes: dict[str, Class],
    *,
    may_start: bool = True,
    added_by: UUID | None = None,
) -> User | None:
    """One roster row becomes one account.

    Students arrive active when the school is covered by an invoice that is
    not overdue, and invited otherwise - the same rule adding one child uses,
    passed in so this route cannot drift from it. Their parent still has to
    consent before they can learn, and that gate is the consent record's,
    not this one's. Teachers
    arrive invited, because an invitation is how a teacher sets a password.
    """

    values = {str(key): str(value) for key, value in row.values.items()}
    first_name = values.get("first_name", "").strip()
    last_name = values.get("last_name", "").strip() or None
    is_student = row.kind is OnboardingRowKind.STUDENT
    admission_number = (values.get("admission_number") or "").strip() or None
    user = None
    if is_student and admission_number is not None:
        # The admission number is the school's own name for the child, so a
        # second roster carrying it is the same child again and not a new one.
        # Imports add missing pupils; they are not an edit of an existing record.
        user = await session.scalar(
            select(User).where(
                User.school_id == school.id,
                User.role == UserRole.STUDENT,
                func.lower(User.admission_number) == admission_number.lower(),
            )
        )
    if not is_student:
        email = (values.get("email") or "").strip().casefold()
        user = await session.scalar(
            select(User).where(
                User.school_id == school.id,
                User.role == UserRole.TEACHER,
                func.lower(User.email) == email,
            )
        )
    if user is not None:
        return user if not is_student else None
    else:
        user = User(
            school_id=school.id,
            role=UserRole.STUDENT if is_student else UserRole.TEACHER,
            date_of_birth=_parse_date(values.get("date_of_birth", "")) if is_student else None,
            auth_method=AuthMethod.EMAIL_PASSWORD,
            first_name=first_name,
            last_name=last_name,
            email=(values.get("email") or "").casefold() or None,
            admission_number=admission_number if is_student else None,
            # Same rule as adding one child: active only when covered by an
            # invoice that is not overdue. A rule on one route is a rule the
            # other two bypass.
            status=(
                (UserStatus.ACTIVE if may_start else UserStatus.INVITED)
                if is_student
                else UserStatus.INVITED
            ),
            added_by_user_id=added_by,
        )
        session.add(user)
    await session.flush()
    # The pinned id first, the folded name only for rows that predate it. A
    # name is what the school renames; an id is not. T18, 20 November.
    # getattr, because this is also reached with row objects that stand in
    # for an OnboardingRow and do not carry the column.
    pinned_class_id = getattr(row, "class_id", None)
    school_class = (
        await session.get(Class, pinned_class_id)
        if pinned_class_id is not None
        else classes.get(row.normalised_class_name or "")
    )
    if is_student and school_class is not None:
        await _hold_enrollment(session, user.id, school_class.id)
    return user


async def _hold_enrollment(session: AsyncSession, student_id: UUID, class_id: UUID) -> None:
    """Enrol a child in a class unless they are already in it."""

    found = await session.scalar(
        select(StudentClassEnrollment.id).where(
            StudentClassEnrollment.student_id == student_id,
            StudentClassEnrollment.class_id == class_id,
        )
    )
    if found is None:
        session.add(StudentClassEnrollment(student_id=student_id, class_id=class_id))


async def pay_step_quotes(
    session: AsyncSession, school: School
) -> dict[PricingPlan, PerStudentQuote] | None:
    """What the pay step would invoice on each plan, until the school is activated (S73).

    The plan panel used the subscription's headcount, which before activation
    counts a held roster rather than the one just confirmed, and quoted the
    plan the school is not on at the standard rate. The pay step prices
    neither way: it counts the confirmed rows and uses the school's own rate
    on whichever plan is chosen. This prices both plans exactly as choose_plan
    would, so the panel matches the invoice. None once the school is active,
    or before it has confirmed anything.
    """

    record = await session.scalar(
        select(SchoolOnboarding).where(SchoolOnboarding.school_id == school.id)
    )
    if record is None or record.stage not in {
        OnboardingStage.CONFIRMED,
        OnboardingStage.AWAITING_PAYMENT,
    }:
        return None
    rows = await _rows(session, record.id)
    headcount = sum(1 for row in rows if row.countable and row.kind is OnboardingRowKind.STUDENT)
    return {
        plan: _quote(school, headcount, plan) for plan in (PricingPlan.ANNUAL, PricingPlan.PER_TERM)
    }
