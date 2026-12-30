"""The retention schedule's own clocks, apart from the 180-day erasure (S195).

- 4.1: the roster record, thirty days after a school's child leaves.
- 4.2, 4.3: a member of staff's account thirty days after it closes, and a
  parent's thirty days after their last child leaves.
- 4.5: proof of a consent, twelve months after the child's account closes.
- 6: safety records, twelve months after each was made.
- 7.3: sign-in records, twelve months.

Learning records keep the 180 days Lydia confirmed on 28 December. Clearing the
roster record leaves them pointing at an account that names nobody.
"""

from __future__ import annotations

import secrets
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from nevo.db.models.account import ConsentRecord, StudentClassEnrollment, User
from nevo.db.models.auth import AuthAuditEvent, AuthLoginAttempt, AuthSession
from nevo.db.models.consent import ParentLink
from nevo.db.models.product import SchoolInvitation
from nevo.db.models.retention import KeptConsent
from nevo.db.models.safety import ContentSafetyEvent
from nevo.domain.accounts.vocabulary import UserRole, UserStatus
from nevo.retention.anonymisation import ANONYMISED_FIRST_NAME, ANONYMISED_LAST_NAME

ACCOUNT_DAYS = 30
CONSENT_MONTHS = 12
SAFETY_MONTHS = 12
SIGN_IN_MONTHS = 12

STAFF = (UserRole.TEACHER, UserRole.SENCO_ADMIN, UserRole.OTHER_ADMIN)


@dataclass(frozen=True, slots=True)
class ScheduleResult:
    roster_records: int
    staff_accounts: int
    parent_accounts: int
    consents: int
    safety_records: int
    sign_in_records: int

    def summary(self) -> str:
        names = (
            "roster records",
            "staff accounts",
            "parent accounts",
            "kept consents",
            "safety records",
            "sign-in records",
        )
        return "removed " + ", ".join(
            f"{count} {name}" for count, name in zip(astuple(self), names, strict=True)
        )


async def apply_schedule(
    sessions: async_sessionmaker[AsyncSession],
    *,
    storage: Any,
    consent_storage: Any = None,
    now: datetime | None = None,
) -> ScheduleResult:
    now = now or datetime.now(UTC)
    # The children first: a consent is copied with the parent's name on it, and
    # the parent's own account goes on the same day.
    roster = await _each(sessions, _children_to_clear(now), now, _clear_roster_record, storage)
    staff = await _each(sessions, _staff_to_close(now), now, _close_account, storage)
    parents = await _each(sessions, _parents_to_close(now), now, _close_account, storage)
    return ScheduleResult(
        roster_records=roster,
        staff_accounts=staff,
        parent_accounts=parents,
        consents=await _expire_consents(sessions, now, storage, consent_storage),
        safety_records=await _expire(
            sessions, (ContentSafetyEvent, ContentSafetyEvent.created_at), now, SAFETY_MONTHS
        ),
        sign_in_records=await _expire(
            sessions, (AuthLoginAttempt, AuthLoginAttempt.occurred_at), now, SIGN_IN_MONTHS
        )
        + await _expire(sessions, (AuthAuditEvent, AuthAuditEvent.occurred_at), now, SIGN_IN_MONTHS)
        + await _expire(sessions, (AuthSession, AuthSession.expires_at), now, SIGN_IN_MONTHS),
    )


# -- who is due ---------------------------------------------------------------


def _children_to_clear(now: datetime) -> Any:
    return select(User.id).where(
        User.role == UserRole.STUDENT,
        # A /me learner is on no roster.
        User.school_id.is_not(None),
        User.purpose_ended_at <= now - timedelta(days=ACCOUNT_DAYS),
        User.anonymised_at.is_(None),
        User.retention_purged_at.is_(None),
    )


def _staff_to_close(now: datetime) -> Any:
    return select(User.id).where(
        User.role.in_(STAFF),
        User.status == UserStatus.DEACTIVATED,
        User.deactivated_at <= now - timedelta(days=ACCOUNT_DAYS),
        User.anonymised_at.is_(None),
    )


def _parents_to_close(now: datetime) -> Any:
    """Parents all of whose children left thirty days ago, or closed themselves."""

    child = aliased(User)
    before = now - timedelta(days=ACCOUNT_DAYS)
    linked = select(ParentLink.id).where(ParentLink.parent_id == User.id)
    still_here = linked.join(child, child.id == ParentLink.student_id).where(
        or_(child.purpose_ended_at.is_(None), child.purpose_ended_at > before)
    )
    return select(User.id).where(
        User.role == UserRole.PARENT_GUARDIAN,
        User.anonymised_at.is_(None),
        ~still_here.exists(),
        or_(linked.exists(), User.deactivated_at <= before),
    )


async def _each(sessions: Any, due: Any, now: datetime, act: Any, storage: Any) -> int:
    """One transaction each, checked again under a lock, so one failure stops one."""

    async with sessions() as session:
        wanted = list(await session.scalars(due))
    done = 0
    for user_id in wanted:
        async with sessions.begin() as session:
            user = await session.scalar(
                due.with_only_columns(User).where(User.id == user_id).with_for_update(of=User)
            )
            if user is not None:
                await act(session, user, now, storage)
                done += 1
    return done


# -- what is cleared ----------------------------------------------------------


def _clear_person(user: User, *, first_name: str, last_name: str, now: datetime) -> None:
    user.first_name, user.last_name = first_name, last_name
    user.email = None
    user.login_identifier = f"deleted-{secrets.token_hex(8)}"
    for name in (
        "password_hash",
        "pin_hash",
        "sso_external_id",
        "admission_number",
        "preferred_name",
        "date_of_birth",
        "avatar_tone",
        "avatar_shape",
        "avatar_colourway",
    ):
        setattr(user, name, None)
    user.status = UserStatus.DEACTIVATED
    user.deactivated_at = user.deactivated_at or now
    user.anonymised_at = now


async def _delete_photos(user: User, storage: Any) -> None:
    if storage is None or not storage.configured:
        raise RuntimeError("Retention storage is unavailable")
    for path in await storage.list_paths(f"images/profiles/{user.id}"):
        await storage.delete(path)
    user.preferences = {
        key: value for key, value in (user.preferences or {}).items() if key != "profileImagePath"
    }


async def _clear_roster_record(
    session: AsyncSession, student: User, now: datetime, storage: Any
) -> None:
    from nevo.retention.purge import delete_records_naming

    await _delete_photos(student, storage)
    await keep_consents(session, student)
    await delete_records_naming(session, student)
    await session.execute(
        delete(StudentClassEnrollment).where(StudentClassEnrollment.student_id == student.id)
    )
    _clear_person(
        student, first_name=ANONYMISED_FIRST_NAME, last_name=ANONYMISED_LAST_NAME, now=now
    )


async def _close_account(session: AsyncSession, user: User, now: datetime, storage: Any) -> None:
    parent = user.role is UserRole.PARENT_GUARDIAN
    await _delete_photos(user, storage)
    if parent:
        for link in await session.scalars(
            select(ParentLink).where(ParentLink.parent_id == user.id)
        ):
            link.parent_name = "Former Parent"
            link.parent_contact = f"deleted-{secrets.token_hex(8)}"
    else:
        # A teacher's account has the id of the invitation it came from.
        invitation = await session.get(SchoolInvitation, user.id)
        if invitation is not None:
            invitation.first_name = invitation.last_name = invitation.email = None
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revocation_reason="user_unavailable")
    )
    user.preferences = {}
    _clear_person(user, first_name="Former", last_name="Parent" if parent else "Staff", now=now)


# -- consents -----------------------------------------------------------------


async def keep_consents(session: AsyncSession, student: User) -> set[str]:
    """Copy the child's answered consents out, and return the forms they rest on.

    Called when the roster record goes and again when everything does. The
    second finds the names already cleared, so it adds what is missing and
    never replaces a copy that has them.
    """

    held = {
        row.consent_type: row
        for row in await session.scalars(
            select(KeptConsent).where(KeptConsent.child_id == student.id)
        )
    }
    for record in await session.scalars(
        select(ConsentRecord).where(
            ConsentRecord.subject_user_id == student.id, ConsentRecord.confirmed_at.is_not(None)
        )
    ):
        if record.consent_type.value in held:
            continue
        link = (
            await session.get(ParentLink, record.consent_holder_parent_link_id)
            if record.consent_holder_parent_link_id
            else None
        )
        giver = (
            await session.get(User, record.confirmed_by_parent_id)
            if record.confirmed_by_parent_id
            else None
        )
        kept = KeptConsent(
            child_id=student.id,
            school_id=student.school_id,
            child_name=_name(student),
            consent_type=record.consent_type.value,
            status=record.status.value,
            given_by_name=record.parent_name_on_form
            or _name(giver)
            or (link.parent_name if link else None),
            relationship=record.parent_relationship,
            given_via=record.confirmed_via.value if record.confirmed_via else None,
            given_at=record.confirmed_at,
            signed_on=record.signed_on,
            notice_version=record.notice_version,
            last_changed_at=record.last_changed_at,
            evidence_storage_path=record.evidence_storage_path,
            account_closed_at=student.purpose_ended_at or datetime.now(UTC),
        )
        session.add(kept)
        held[kept.consent_type] = kept
    return {row.evidence_storage_path for row in held.values() if row.evidence_storage_path}


def _name(user: User | None) -> str | None:
    if user is None or user.anonymised_at is not None:
        return None
    return " ".join(part for part in (user.first_name, user.last_name) if part) or None


async def _expire_consents(sessions: Any, now: datetime, storage: Any, consent_storage: Any) -> int:
    async with sessions.begin() as session:
        due = list(
            await session.scalars(
                select(KeptConsent)
                .where(
                    KeptConsent.account_closed_at <= now - func.make_interval(0, CONSENT_MONTHS),
                    # Its records are still here, so its erasure has not finished.
                    ~select(ConsentRecord.id)
                    .where(ConsentRecord.subject_user_id == KeptConsent.child_id)
                    .exists(),
                )
                .with_for_update()
            )
        )
        for path in {row.evidence_storage_path for row in due if row.evidence_storage_path}:
            for store in (storage, consent_storage):
                if store is not None:
                    await store.delete(path)
        for row in due:
            await session.delete(row)
    return len(due)


# -- everything with a plain age ----------------------------------------------


async def _expire(sessions: Any, aged: tuple[Any, Any], now: datetime, months: int) -> int:
    model, moment = aged
    async with sessions.begin() as session:
        gone = await session.scalars(
            delete(model).where(moment <= now - func.make_interval(0, months)).returning(model.id)
        )
        return len(gone.all())
