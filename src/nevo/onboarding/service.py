"""Upload, derive, confirm, pay, activate - the application logic.

Moved out of ``nevo.api.onboarding`` (the router) so the router only parses
requests, calls this service, and shapes responses. This module holds two
kinds of code:

* Pure functions - CSV parsing, deriving classes from rows, proposing class
  merges, and assembling an :class:`OnboardingSnapshot`. These take plain
  data (or duck-typed row/record objects) and do no I/O.
* :class:`OnboardingService`, which orchestrates a
  ``SqlAlchemyOnboardingRepository`` (``nevo.onboarding.repositories``) to
  carry out one route's worth of work inside the one request-scoped
  transaction the router already owns.

A few of these functions raise ``fastapi.HTTPException`` directly rather than
a domain error translated by the router, breaking from the pattern in
``nevo.consent.service`` / ``nevo.exports.service``. That is deliberate and
narrow: ``_read_rows`` already raised ``HTTPException`` before this refactor,
and ``tests/test_onboarding_funnel.py`` and
``tests/test_class_merges_and_subject_spelling.py`` construct it directly and
assert on ``.detail``, so changing that shape would be a behaviour change the
task asked this refactor not to make. The same convention is kept for the
other onboarding-specific refusals in this module so error handling here is
one shape, not two.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException, status

from nevo.billing.issuance import TERM_DATES_KEY
from nevo.billing.service import quote_per_student
from nevo.db.models.account import School
from nevo.db.models.billing import Invoice
from nevo.db.models.onboarding import OnboardingRow, SchoolOnboarding
from nevo.domain.accounts.classes import academic_session, parse_class_name
from nevo.domain.billing.entities import PerStudentQuote
from nevo.domain.billing.vocabulary import PricingPlan, RateType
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
from nevo.subjects.teacher_import import LEGACY_SEPARATORS

if TYPE_CHECKING:  # pragma: no cover - typing only, no runtime import cycle
    from nevo.onboarding.repositories import ActivationBatch, SqlAlchemyOnboardingRepository

#: A school file is a spreadsheet exported as CSV. Anything larger than this
#: is not a school's roster, and reading it into memory would be a way to take
#: the API down from a file upload.
MAX_UPLOAD_BYTES = 2_000_000

#: The student roster, final columns. SCRUM-203.
#:
#: The guardian's contact is required and their name is not: the parent supplies
#: their own at account setup, so a school pre-filling it is a convenience. A
#: proprietor should not have to go and find a parent's full name before a child
#: can be enrolled.
STUDENT_COLUMNS = (
    "first_name",
    "last_name",
    "class",
    "date_of_birth",
    "admission_number",
    "guardian_first_name",
    "guardian_last_name",
    "guardian_email",
    "guardian_relationship",
)

#: Columns a student row must actually carry a value in, and why each one
#: blocks rather than warns:
#:
#: No class and the child has nowhere to go. No date of birth and age cannot be
#: derived, which SCRUM-168 needs. No admission number and the child cannot
#: identify themselves at the door or be matched on a re-upload. No guardian
#: email and consent cannot be requested, so the child can never be activated.
REQUIRED_STUDENT_COLUMNS = (
    "first_name",
    "last_name",
    "class",
    "date_of_birth",
    "admission_number",
    "guardian_email",
)

#: The teacher roster, final columns. One row per thing a teacher teaches.
#:
#: A teacher taking three class-and-subject combinations appears three times,
#: and those three rows merge into one teacher holding three assignments. The
#: alternative - one row with a list of subjects and a list of classes - cross
#: multiplies wrongly: "Maths; Further Maths" against "JSS 2A; SS1" would
#: assign Further Maths to JSS 2A and Maths to SS1, neither of which she
#: teaches.
TEACHER_COLUMNS = ("first_name", "last_name", "email", "subject", "class")

#: All of them. A row missing the subject or the class is not an assignment,
#: and a row without an email cannot be attached to a person at all.
REQUIRED_TEACHER_COLUMNS = TEACHER_COLUMNS

#: Teachers are free; students are what a school pays for. Adding a teacher
#: after activation therefore costs nothing and adding a student does.
BILLABLE_KIND = OnboardingRowKind.STUDENT

#: Words a school writes for a column we call something else.
#:
#: Tolerance in the same spirit as reading four date formats: a file that says
#: "Surname" is not a malformed file. This list is also what makes the
#: generated templates importable, since the readable heading has to fold back
#: to the column the parser wants - a round trip the template test asserts.
#:
#: The guardian_* aliases matter for a different reason. Schools keep old
#: copies of the template, and the columns were called parent_* until
#: SCRUM-203. A file downloaded last week still imports.
COLUMN_ALIASES = {
    "surname": "last_name",
    "family_name": "last_name",
    "other_names": "first_name",
    "given_name": "first_name",
    "given_names": "first_name",
    "forename": "first_name",
    "dob": "date_of_birth",
    "date_of_birth_yyyy_mm_dd": "date_of_birth",
    "class_name": "name",
    "classes": "class",
    # What the drawn template actually says. Punctuation is stripped to a
    # space, so "Class(es)" arrives here as class_es.
    "class_es": "class",
    "subjects": "subject",
    "e_mail": "email",
    "email_address": "email",
    # The child's own identifier. Always read to a person as
    # "Student ID / Admission Number", so both halves resolve.
    "student_id": "admission_number",
    "student_id_admission_number": "admission_number",
    "admission_no": "admission_number",
    "admission": "admission_number",
    # Older templates, before the guardian rename.
    "parent_first_name": "guardian_first_name",
    "parent_surname": "guardian_last_name",
    "parent_last_name": "guardian_last_name",
    "parent_name": "guardian_first_name",
    "guardian_name": "guardian_first_name",
    "guardian_surname": "guardian_last_name",
    "parent_email": "guardian_email",
    "guardian_e_mail": "guardian_email",
    "parent_relationship": "guardian_relationship",
    "relationship": "guardian_relationship",
    # The readable heading on the generated template. It has to fold back to
    # the column the parser wants, which is the round trip the template test
    # asserts - and the reason that test exists.
    "relationship_to_the_child": "guardian_relationship",
}

#: Columns a file may still carry that Nevo no longer wants.
#:
#: Ignored rather than rejected. guardian_phone was struck when parent contact
#: became email only, and a school holding last term's template should not be
#: turned away over a column we asked for ourselves.
RETIRED_COLUMNS = frozenset({"guardian_phone", "parent_phone", "phone", "parent_contact"})

#: How a school writes the term a price belongs to.
TERM_LABEL = "Term {term} · {session}"


def _quote(school: School, student_count: int, plan: PricingPlan | None = None) -> PerStudentQuote:
    """Price a headcount the way an invoice run does.

    The same function the scheduled billing uses, so what a school is quoted
    at onboarding and what it is billed later cannot drift apart.
    """

    return quote_per_student(
        plan=plan or school.pricing_plan,
        student_count=student_count,
        rate_type=(RateType.FOUNDING_PARTNER if school.is_founding_partner else RateType.STANDARD),
        per_student_rate=school.per_student_rate,
        rate_locked_until=school.price_lock_expiry,
    )


def _current_term_label(school: School, today: date | None = None) -> str | None:
    """Which term we are in, named the way a school names it.

    From the school's own term start dates, which is the only place that
    knowledge lives. A school that has not configured them has no term to
    name, and returning None is better than guessing at somebody's calendar
    and printing it on a price.
    """

    raw = school.academic_config.get(TERM_DATES_KEY)
    if not isinstance(raw, list) or not raw:
        return None
    starts: list[date] = []
    for item in raw:
        try:
            starts.append(date.fromisoformat(str(item)))
        except ValueError:
            return None
    on = today or datetime.now(UTC).date()
    starts.sort()
    # The last term that has already begun. Before the first, it is the first.
    term = sum(1 for start in starts if start <= on) or 1
    return TERM_LABEL.format(term=term, session=academic_session(on))


def _row_subjects(row: OnboardingRow) -> list[str]:
    """Every subject one teacher row named, in the words the school wrote."""

    raw = str((row.values or {}).get("subject", "") or "")
    return [part.strip() for part in LEGACY_SEPARATORS.split(raw) if part.strip()]


def _derived_classes(rows: list[OnboardingRow]) -> list[DerivedClassView]:
    subjects: dict[str, dict[str, str]] = {}
    for row in rows:
        if row.kind is not OnboardingRowKind.TEACHER or not row.countable:
            continue
        if not row.normalised_class_name:
            continue
        held = subjects.setdefault(row.normalised_class_name, {})
        for name in _row_subjects(row):
            # Keyed on the folded spelling so one class is not listed as
            # teaching Maths and Mathematics; the first spelling seen is the
            # one rendered, and which of two spellings survives for real is
            # settled on the classes screen, not here. SCRUM-204.
            held.setdefault(" ".join(name.split()).casefold(), name)
    found: dict[str, DerivedClassView] = {}
    for row in rows:
        if not row.countable or not row.normalised_class_name or row.class_name is None:
            continue
        parsed = parse_class_name(row.class_name)
        derived = found.get(row.normalised_class_name)
        if derived is None:
            derived = DerivedClassView(
                name=parsed.name,
                normalised_name=row.normalised_class_name,
                year_group=parsed.year_group,
                section=parsed.section,
                student_count=0,
                teacher_count=0,
            )
            found[row.normalised_class_name] = derived
        if row.kind is OnboardingRowKind.STUDENT:
            derived.student_count += 1
        else:
            derived.teacher_count += 1
    for normalised, derived in found.items():
        derived.subjects = sorted(subjects.get(normalised, {}).values())
    return sorted(found.values(), key=lambda item: item.normalised_name)


def _merge_proposals(
    classes: list[DerivedClassView], decided: dict[str, str]
) -> list[ClassMergeProposalView]:
    """Spellings that look like one class and have not been settled yet.

    Only ever proposed. Applying this without asking would be rewriting an
    invoice on a guess about somebody's spacing.
    """

    from nevo.domain.accounts.classes import class_merge_key

    grouped: dict[str, list[DerivedClassView]] = {}
    for derived in classes:
        grouped.setdefault(class_merge_key(derived.normalised_name), []).append(derived)
    proposals = []
    for key, members in sorted(grouped.items()):
        if len(members) < 2 or decided.get(key):
            continue
        # The most-used spelling wins, headcount breaking the tie, then the
        # name itself so the same file always proposes the same answer.
        best = max(members, key=lambda item: (item.student_count, item.name))
        spellings = ", ".join(sorted(item.name for item in members))
        proposals.append(
            ClassMergeProposalView(
                key=key,
                proposed_name=best.name,
                candidates=[
                    MergeCandidateView(
                        name=item.name,
                        normalised_name=item.normalised_name,
                        student_count=item.student_count,
                        teacher_count=item.teacher_count,
                    )
                    for item in sorted(members, key=lambda item: item.normalised_name)
                ],
                student_count=sum(item.student_count for item in members),
                reason=(
                    f"{spellings} differ only in spacing or capitals, so they "
                    "look like one class written several ways."
                ),
            )
        )
    return proposals


def _warning(item: dict[str, str]) -> str:
    if item.get("kind") == "teacher_invitation":
        return f"Teacher invitation for {item.get('name') or 'a teacher'} needs resending"
    return f"Parent consent request for {item.get('name') or 'a student'} needs resending"


def _delivery_failure_view(item: dict[str, str]) -> DeliveryFailureView:
    return DeliveryFailureView(
        kind=str(item.get("kind", "")),
        user_id=UUID(str(item.get("userId"))),
        name=str(item.get("name", "")),
    )


def _import_record_view(kind: str, value: dict[str, object]) -> ImportRecordView:
    return ImportRecordView(
        kind=kind,
        file_name=str(value.get("fileName", "")),
        row_count=int(value.get("rowCount", 0) or 0),
        uploaded_at=datetime.fromisoformat(str(value.get("uploadedAt"))),
    )


def _state(
    record: SchoolOnboarding,
    rows: list[OnboardingRow],
    invoice: Invoice | None,
) -> OnboardingSnapshot:
    classes = _derived_classes(rows)
    merges = _merge_proposals(classes, record.class_merge_decisions or {})
    students = sum(1 for row in rows if row.countable and row.kind is OnboardingRowKind.STUDENT)
    teachers = sum(1 for row in rows if row.countable and row.kind is OnboardingRowKind.TEACHER)
    teachers_found = sorted(
        {
            " ".join(
                str(row.values.get(key) or "").strip() for key in ("first_name", "last_name")
            ).strip()
            or str(row.values.get("email") or "Teacher")
            for row in rows
            if row.countable and row.kind is OnboardingRowKind.TEACHER
        }
    )
    from nevo.domain.billing.vocabulary import InvoiceStatus

    paid = invoice is not None and invoice.status is InvoiceStatus.PAID
    teachers_by_email: dict[str, dict[str, object]] = {}
    for row in rows:
        if not row.countable or row.kind is not OnboardingRowKind.TEACHER:
            continue
        email = str(row.values.get("email") or "").strip().casefold()
        key = email or str(row.id)
        found = teachers_by_email.setdefault(
            key,
            {
                "name": " ".join(
                    str(row.values.get(part) or "").strip() for part in ("first_name", "last_name")
                ).strip()
                or email
                or "Teacher",
                "email": email or None,
                "classes": set(),
            },
        )
        class_name = row.class_name or str(row.values.get("class") or "").strip()
        if class_name:
            found["classes"].add(class_name)
    failures = record.delivery_failures or []
    return OnboardingSnapshot(
        stage=record.stage,
        classes=classes,
        teacher_count=teachers,
        teachers_found=teachers_found,
        teacher_details_found=[
            FoundTeacherView(
                name=found["name"], email=found["email"], classes=sorted(found["classes"])
            )
            for _, found in sorted(teachers_by_email.items())
        ],
        student_count=students,
        delivery_warnings=[_warning(item) for item in failures],
        delivery_failures=[_delivery_failure_view(item) for item in failures],
        rejected=[
            RejectedRowView(
                row_number=row.row_number,
                field=row.rejection_field or "",
                value=row.rejection_value or "",
                reason=row.rejection_reason or "",
                kind=row.kind,
            )
            for row in rows
            if row.rejected
        ],
        class_merges=merges,
        imports=[
            _import_record_view(kind, value)
            for kind, value in sorted((record.imports or {}).items())
        ],
        teacher_invitations_sent=record.teacher_invitations_sent,
        parent_requests_sent=record.parent_requests_sent,
        invoice_id=invoice.id if invoice else None,
        amount_due=invoice.amount if invoice else None,
        currency=invoice.currency.value if invoice else None,
        period_label=invoice.period_label if invoice else None,
        # An unresolved merge blocks confirmation, and the block is here and
        # in the route rather than in a hidden button, because the headcount
        # per class becomes the invoice. SCRUM-204.
        can_confirm=(record.stage is OnboardingStage.UPLOADING and students > 0 and not merges),
        can_choose_plan=record.stage is OnboardingStage.CONFIRMED,
        can_pay=record.stage is OnboardingStage.AWAITING_PAYMENT and not paid,
        can_activate=record.stage is OnboardingStage.AWAITING_PAYMENT and paid,
    )


def _column(name: str) -> str:
    folded = name.strip().casefold()
    # Punctuation a spreadsheet picks up: "Class (es)", "E-mail", "D.O.B".
    for character in "().-/":
        folded = folded.replace(character, " ")
    folded = "_".join(folded.split())
    return COLUMN_ALIASES.get(folded, folded)


def _required(kind: OnboardingRowKind) -> tuple[str, ...]:
    """Which of the columns a row must actually fill in.

    Separate from the header list: a column can be part of the template, and
    so required to be present, without every row having to carry a value.
    Parent name is exactly that.
    """

    if kind is OnboardingRowKind.STUDENT:
        return REQUIRED_STUDENT_COLUMNS
    return REQUIRED_TEACHER_COLUMNS


def _parse_date(value: str) -> date | None:
    """Read a date a school wrote, in the orders a school writes them."""

    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value.strip(), pattern).date()
        except ValueError:
            continue
    return None


def _reject_incomplete(
    row: OnboardingRow,
    values: dict[str, str],
    wanted: tuple[str, ...],
) -> None:
    for column in wanted:
        if values.get(column):
            continue
        row.rejected = True
        row.rejection_field = column
        row.rejection_value = values.get(column, "")
        row.rejection_reason = (
            f"Row {row.row_number} has no {column.replace('_', ' ')}. "
            "Add it to the file, or take the row out before uploading."
        )
        return
    born = values.get("date_of_birth", "")
    if born and _parse_date(born) is None:
        row.rejected = True
        row.rejection_field = "date_of_birth"
        row.rejection_value = born
        # Never resolved by asking the child afterwards, which is the whole
        # point of taking it from the roster.
        row.rejection_reason = (
            f"{born} is not a date Nevo can read. Write it as 2015-04-23, and "
            "take it from the school's own record rather than asking the child."
        )
        return
    email_column = "guardian_email" if "guardian_email" in values else "email"
    email = values.get(email_column) or ""
    if email and "@" not in email:
        row.rejected = True
        row.rejection_field = email_column
        row.rejection_value = email
        row.rejection_reason = f"{email} is not an email address."


def _reject_duplicate_admission_numbers(rows: list[OnboardingRow]) -> None:
    """Two children sharing an identity is the same failure as none. SCRUM-203.

    The admission number is how a child identifies themselves at the door and
    how a re-upload is matched to the right row. Two rows carrying one number
    means one of those children signs in as the other, so the later row is
    refused and named rather than quietly overwriting the earlier one.
    """

    seen: dict[str, int] = {}
    for row in rows:
        if row.kind is not OnboardingRowKind.STUDENT or row.rejected:
            continue
        raw = (row.values or {}).get("admission_number", "")
        number = " ".join(str(raw).split()).casefold()
        if not number:
            continue
        first = seen.get(number)
        if first is None:
            seen[number] = row.row_number
            continue
        row.rejected = True
        row.rejection_field = "admission_number"
        row.rejection_value = str((row.values or {}).get("admission_number", ""))
        row.rejection_reason = (
            f"Row {row.row_number} has the same admission number as row {first}. "
            "Two children cannot share one, because it is how each of them "
            "signs in. Give this row its own number, or take it out."
        )


def _read_rows(raw: bytes, kind: OnboardingRowKind) -> list[OnboardingRow]:
    """Turn an uploaded file into rows, keeping every line it could not use.

    A count of failures is not enough: a school uploading four hundred
    children will not notice thirty missing, so each rejection carries its
    line, its field, the value that caused it and a sentence to act on.

    Raises ``fastapi.HTTPException`` rather than a domain error: it always
    has, and ``tests/test_onboarding_funnel.py`` constructs this function and
    asserts on ``HTTPException.detail`` directly.
    """

    from nevo.db.models.onboarding import OnboardingRow

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "unreadable_file",
                "message": (
                    "Save the file as CSV from your spreadsheet and upload it "
                    "again. This one is not text Nevo can read."
                ),
            },
        ) from error
    reader = csv.DictReader(io.StringIO(text))
    headers = {_column(name) for name in (reader.fieldnames or [])}
    # Only the columns whose values are required. A column the template offers
    # but does not insist on - a guardian's name, the relationship - is
    # optional as a header too, so last term's copy of the template still
    # imports. Refusing a file for a header we ourselves made optional is the
    # drift SCRUM-199 exists to prevent, arriving from the other direction.
    missing = [column for column in _required(kind) if column not in headers]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "missing_columns",
                "message": (
                    "This file is missing "
                    + ", ".join(column.replace("_", " ") for column in missing)
                    + ". Download the template and upload it again."
                ),
                "missingColumns": missing,
            },
        )
    rows: list[OnboardingRow] = []
    for number, raw_row in enumerate(reader, start=2):  # row 1 is the header
        values = {_column(key): (value or "").strip() for key, value in raw_row.items() if key}
        row = OnboardingRow(kind=kind, row_number=number, values=values)
        class_name = values.get("class", "")
        if class_name:
            row.class_name = parse_class_name(class_name).name
            from nevo.domain.accounts.classes import normalise_class_name

            row.normalised_class_name = normalise_class_name(class_name)
        _reject_incomplete(row, values, _required(kind))
        rows.append(row)
    _reject_duplicate_admission_numbers(rows)
    return rows


class OnboardingService:
    """Orchestrates onboarding persistence for one request's transaction.

    Constructed per request (see ``nevo.onboarding.wiring``) over the same
    ``AsyncSession`` the router's ``DatabaseSession`` dependency already
    holds, so every step a route takes - reading the record, mutating rows,
    raising an invoice - shares the one transaction the router commits at the
    end, exactly as the handlers did before this was a service.
    """

    def __init__(self, repository: SqlAlchemyOnboardingRepository) -> None:
        self._repository = repository

    # -- plain reads/writes, used by routes whose exact gate has to stay
    # visible in the router's own source (tests pin it there). --

    async def already_running(self, school_id: UUID | None) -> bool:
        return await self._repository.already_running(school_id)

    async def get_or_create_record(self, school_id: UUID | None) -> SchoolOnboarding:
        return await self._repository.get_or_create(school_id)

    async def list_rows(self, onboarding_id: UUID) -> list[OnboardingRow]:
        return await self._repository.list_rows(onboarding_id)

    async def get_invoice(self, record: SchoolOnboarding) -> Invoice | None:
        return await self._repository.get_invoice(record)

    async def get_school(self, school_id: UUID | None) -> School | None:
        return await self._repository.get_school(school_id)

    async def snapshot_for_record(self, record: SchoolOnboarding) -> OnboardingSnapshot:
        return await self._repository.snapshot_for(record)

    # -- fully orchestrated routes --

    async def get_state(self, school_id: UUID | None) -> OnboardingSnapshot | None:
        record = await self._repository.find(school_id)
        if record is None:
            return None
        return await self._repository.snapshot_for(record)

    async def replace_import(
        self,
        record: SchoolOnboarding,
        *,
        kind: OnboardingRowKind,
        raw: bytes,
        filename: str | None,
    ) -> OnboardingSnapshot:
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": "file_too_large",
                    "message": (
                        "That file is larger than a school roster. Check you picked the right one."
                    ),
                },
            )
        read = _read_rows(raw, kind)
        return await self._repository.replace_import(
            record, kind=kind, rows=read, filename=filename
        )

    async def apply_class_corrections(
        self,
        record: SchoolOnboarding,
        school_id: UUID | None,
        corrections,
    ) -> OnboardingSnapshot:
        return await self._repository.apply_class_corrections(record, school_id, corrections)

    async def apply_merge_decisions(
        self,
        record: SchoolOnboarding,
        school_id: UUID | None,
        decisions,
    ) -> OnboardingSnapshot:
        rows = await self._repository.list_rows(record.id)
        proposals = {
            proposal.key: proposal
            for proposal in _merge_proposals(
                _derived_classes(rows), record.class_merge_decisions or {}
            )
        }
        unknown = [decision.key for decision in decisions if decision.key not in proposals]
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "merge_not_proposed",
                    "message": (
                        "Nevo is not proposing that merge. Read the list again - it "
                        "changes when the file does."
                    ),
                    "keys": unknown,
                },
            )
        return await self._repository.apply_merge_decisions(record, school_id, decisions, proposals)

    async def confirm(self, record: SchoolOnboarding, school_id: UUID | None) -> OnboardingSnapshot:
        return await self._repository.confirm(record, school_id)

    async def choose_plan(
        self,
        record: SchoolOnboarding,
        school: School,
        plan: PricingPlan,
    ) -> OnboardingSnapshot:
        return await self._repository.choose_plan(record, school, plan)

    async def quote_addition(
        self, school_id: UUID | None, *, students: int
    ) -> tuple[PerStudentQuote, str | None]:
        school = await self._repository.get_school(school_id)
        assert school is not None
        return _quote(school, students), _current_term_label(school)

    async def activate_accounts(
        self,
        school: School,
        record: SchoolOnboarding,
        actor_id: UUID,
        *,
        may_start: bool,
    ) -> ActivationBatch:
        return await self._repository.activate_accounts(
            school, record, actor_id, may_start=may_start
        )

    async def record_delivery_outcome(
        self,
        school_id: UUID | None,
        *,
        failures: list[dict[str, str]],
        invitations_sent: int,
        requests_sent: int,
    ) -> OnboardingSnapshot:
        return await self._repository.record_delivery_outcome(
            school_id,
            failures=failures,
            invitations_sent=invitations_sent,
            requests_sent=requests_sent,
        )
