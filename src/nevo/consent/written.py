"""The paper route, and the notice a parent actually signed.

A school with four hundred children will not get four hundred email replies.
Without a paper route the children whose parents did not answer cannot learn,
and the school blames Nevo rather than its own parents. Digital stays the
default - it produces the stronger record and gives Nevo a direct line to the
parent - and paper exists beside it.

Nevo supplies the form rather than the school writing one. A school's own
generic permission slip does not mention that lesson text is processed outside
Nigeria, and that is exactly the line a school cannot be left to draft.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.product_common import can_access_student
from nevo.db.models.account import ConsentRecord, User
from nevo.db.models.consent import ParentLink
from nevo.domain.accounts.vocabulary import ConsentMethod, ConsentStatus, ConsentType
from nevo.domain.consent.vocabulary import ConsentConfirmationSource
from nevo.intelligence.compliance_audit import render_simple_pdf
from nevo.storage import StorageError, SupabaseStorage

#: The version of the privacy notice this form carries. Stored on every
#: consent record taken against it, because "the parent consented" means
#: nothing without what they were shown when they did.
NOTICE_VERSION = "2026-09-v1"

#: Where lesson content is processed. Named rather than described, because a
#: parent consenting to a transfer out of Nigeria is entitled to know to whom.
PROCESSORS_OUTSIDE_NIGERIA = (
    "Anthropic (United States) - writes and adapts lesson material",
    "OpenAI (United States) - draws lesson illustrations",
    "YarnGPT - reads lesson text aloud",
)


def consent_form_lines(*, school_name: str, student_name: str | None = None) -> list[str]:
    """The form's text, so the wording is testable rather than only printable."""

    child = student_name or "________________________________"
    return [
        "Nevo parental consent form",
        f"School: {school_name}",
        f"Child's name: {child}",
        "",
        # "to the way your child learns best" was the learning-styles claim
        # taken off the child's side on 17 Oct; Lydia and counsel's words
        # replace it (L125, 2 Dec).
        "Nevo changes how a lesson is taught as your child works through it,",
        "based on what they answer and how they go about it. Your school has",
        "asked for your permission before your child begins.",
        "",
        "What Nevo keeps: your child's name and class, the lessons they open,",
        "how long they spend on each part, and what they answer. Your child's",
        "work is used to help them learn and is shown to their teacher.",
        "",
        "1. I give permission for my child to use Nevo.",
        "   Signed: ______________________  Date: ______________",
        "",
        "2. SEPARATE PERMISSION - processing outside Nigeria.",
        "   Some lesson text is sent to these companies, which are outside",
        "   Nigeria, to write and read lesson material:",
        *[f"   - {processor}" for processor in PROCESSORS_OUTSIDE_NIGERIA],
        "   Tick and sign only if you agree to this.",
        "   [ ] I agree    Signed: ______________________  Date: ____________",
        "",
        "You can withdraw either permission at any time, and it is no harder",
        "than giving it: use the link in the email Nevo sends you, or tell",
        "your school and they will pass it on.",
        "",
        "Parent's name (please print): ______________________________",
        "Relationship to the child: _________________________________",
        "",
        f"Privacy notice version {NOTICE_VERSION}. Keep the top copy; return",
        "this page to the school office.",
    ]


def render_consent_form(*, school_name: str, student_name: str | None = None) -> bytes:
    """The printable form, generated here so every school's is the same one."""

    return render_simple_pdf(consent_form_lines(school_name=school_name, student_name=student_name))


#: A phone photograph of a form, which is what a school office produces.
ACCEPTED_EVIDENCE = {"image/jpeg", "image/png", "image/webp", "image/heic", "application/pdf"}

MAX_EVIDENCE_BYTES = 10_000_000


class WrittenConsentError(Exception):
    """A written-consent request that cannot be recorded as asked."""


class ConsentHolderNotLinked(WrittenConsentError):
    pass


class SignedInFuture(WrittenConsentError):
    pass


class UnsupportedEvidence(WrittenConsentError):
    pass


class EvidenceTooLarge(WrittenConsentError):
    pass


class ConsentWithdrawn(WrittenConsentError):
    def __init__(self, consent_type: ConsentType) -> None:
        self.consent_type = consent_type
        super().__init__(consent_type.value)


class StudentNotFound(WrittenConsentError):
    pass


@dataclass
class RecordedWrittenConsent:
    student_id: UUID
    consent_types: list[ConsentType]
    parent_name: str
    parent_relationship: str
    signed_on: date
    notice_version: str
    evidence_storage_path: str | None
    uploaded_by: UUID
    uploaded_at: datetime
    parent_notified: bool
    consent_holder_link_id: UUID | None


async def student_for_consent(session: AsyncSession, actor: User, student_id: UUID) -> User:
    """The child this form is about, if this person may see them at all."""

    if not await can_access_student(session, actor, student_id):
        raise StudentNotFound()
    student = await session.get(User, student_id)
    if student is None:
        raise StudentNotFound()
    return student


def _storage() -> SupabaseStorage:
    from nevo.audio.config import AudioSettings

    settings = AudioSettings()
    key = settings.supabase_service_role_key
    return SupabaseStorage(
        base_url=str(settings.supabase_url) if settings.supabase_url else None,
        service_role_key=key.get_secret_value() if key else None,
        bucket=settings.supabase_storage_bucket,
        # Never public: this is a photograph of a signed form carrying a
        # parent's name and signature.
        public=False,
        signed_url_ttl_seconds=settings.supabase_signed_url_ttl_seconds,
    )


async def store_evidence(student_id: UUID, *, filename: str | None, content_type: str | None, raw: bytes) -> str | None:
    """Keep the photograph of the form as the evidence behind the record."""

    if content_type not in ACCEPTED_EVIDENCE:
        raise UnsupportedEvidence()
    if len(raw) > MAX_EVIDENCE_BYTES:
        raise EvidenceTooLarge()
    storage = _storage()
    if not storage.configured:
        # The record is worth keeping even where the photograph cannot be:
        # refusing would lose the consent as well as the evidence.
        return None
    suffix = (filename or "form").rsplit(".", 1)[-1][:8] or "jpg"
    digest = hashlib.sha256(raw).hexdigest()
    path = f"consent/written/{student_id}/{digest}.{suffix}"
    try:
        await storage.upload(path, raw, content_type=content_type)
    except StorageError:
        return None
    return path


async def _tell_the_parent(session: AsyncSession, student: User) -> bool:
    """Tell the parent what was recorded, and how to undo it.

    Withdrawal has to be at least as easy as giving, and a parent who consented
    on paper and never touches the platform otherwise has no route at all
    unless they are sent one.
    """

    from nevo.db.models.frontend_support import Notification
    from nevo.domain.accounts.vocabulary import NotificationCategory, NotificationType, UserRole

    link = await session.scalar(
        select(ParentLink)
        .where(ParentLink.student_id == student.id)
        .order_by(ParentLink.created_at.desc())
    )
    if link is None or link.parent_id is None:
        return False
    session.add(
        Notification(
            recipient_id=link.parent_id,
            recipient_role=UserRole.PARENT_GUARDIAN.value,
            type=NotificationType.CONSENT_ACTION_REQUIRED.value,
            title="Your consent form has been recorded",
            description=(
                f"Your school recorded the form you signed for {student.first_name}. "
                "You can see what Nevo holds, and withdraw your consent, from "
                "your parent dashboard."
            ),
            navigates_to="/parent",
            category=NotificationCategory.CONSENT.value,
        )
    )
    return True


async def record_written_consent(
    session: AsyncSession,
    *,
    actor: User,
    student: User,
    parent_name: str,
    parent_relationship: str,
    signed_on: date,
    consent_types: list[ConsentType],
    consent_holder_link_id: UUID | None,
    notice_version: str,
    storage_path: str | None,
) -> RecordedWrittenConsent:
    """Record a signed form, with the parent named as the person who consented.

    The school is recorded as the uploader, not as the consenting party. Those
    are different facts and the record now keeps them apart.
    """

    student_id = student.id
    if consent_holder_link_id is not None:
        holder = await session.scalar(
            select(ParentLink).where(
                ParentLink.id == consent_holder_link_id,
                ParentLink.student_id == student_id,
                ParentLink.school_id == actor.school_id,
            )
        )
        if holder is None:
            raise ConsentHolderNotLinked()
    if signed_on > datetime.now(UTC).date():
        raise SignedInFuture()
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
            raise ConsentWithdrawn(consent_type)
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
    notified = await _tell_the_parent(session, student)
    return RecordedWrittenConsent(
        student_id=student_id,
        consent_types=deduped_types,
        parent_name=parent_name.strip(),
        parent_relationship=parent_relationship.strip(),
        signed_on=signed_on,
        notice_version=notice_version,
        evidence_storage_path=storage_path,
        uploaded_by=actor.id,
        uploaded_at=now,
        parent_notified=notified,
        consent_holder_link_id=consent_holder_link_id,
    )
