"""S195: the retention schedule's own clocks, on a disposable database."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from nevo.db.models.account import ConsentRecord, School, StudentClassEnrollment, User
from nevo.db.models.auth import AuthLoginAttempt
from nevo.db.models.consent import ParentLink
from nevo.db.models.frontend_support import Notification
from nevo.db.models.retention import KeptConsent
from nevo.db.models.safety import ContentSafetyEvent
from nevo.db.models.signal_event import SignalEvent
from nevo.retention.service import RetentionService
from nevo.student_roster.errors import RetentionPurgedError
from nevo.student_roster.repositories import SqlAlchemyStudentRosterRepository
from tests.retention.test_purge_runtime import Storage

URL = os.getenv("NEVO_RUNTIME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="Disposable database required")

NOW = datetime.now(UTC)


def _ago(days):
    return NOW - timedelta(days=days)


def _person(school_id, role, *, left=None, **extra):
    return User(
        id=uuid4(),
        school_id=school_id,
        role=role,
        auth_method="email_password",
        first_name=extra.pop("first_name", "Halima"),
        last_name=extra.pop("last_name", "Okonjo-Bright"),
        email=f"{uuid4().hex}@example.com",
        status="deactivated" if left else "active",
        deactivated_at=left,
        **extra,
    )


def _consent(child, parent, **extra):
    return ConsentRecord(
        subject_user_id=child.id,
        consent_type="data_processing",
        status="confirmed",
        confirmed_via="digital",
        confirmation_source="parent",
        confirmed_by_parent_id=parent.id,
        confirmed_at=_ago(300),
        notice_version="1.0",
        **extra,
    )


def _link(school_id, child, parent):
    return ParentLink(
        school_id=school_id,
        student_id=child.id,
        parent_id=parent.id,
        account_created=True,
        parent_name="Bisi Okonjo-Bright",
        parent_contact=parent.email,
        contact_method="email",
    )


def _event(child, days):
    return ContentSafetyEvent(
        school_id=child.school_id,
        student_id=child.id,
        phase="ask_nevo.student",
        action="block",
        categories=["self_harm"],
        review_material="what the child typed",
        policy_version="test",
        model="test",
        created_at=_ago(days),
    )


async def _school(session):
    school = School(
        id=uuid4(),
        name="Schedule test",
        school_code=uuid4().hex[:8],
        school_url_slug=uuid4().hex,
        auth_method="email_password",
    )
    session.add(school)
    await session.flush()
    return school.id


def scenario(work):
    async def run():
        parsed = make_url(URL)
        assert parsed.host in {"127.0.0.1", "localhost"}
        assert parsed.database == "nevo_adaptation_tests"
        engine = create_async_engine(URL, poolclass=NullPool)
        try:
            storage, forms = Storage(), Storage()
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            service = RetentionService(
                sessions, storage=storage, receipt_key="test-audit-key", consent_storage=forms
            )
            await work(sessions, service, storage, forms)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_thirty_days_clears_who_a_child_was_and_leaves_their_learning():
    async def work(sessions, service, storage, forms):
        async with sessions.begin() as session:
            school = await _school(session)
            gone, recent, staying = (
                _person(school, "student", left=_ago(31), admission_number=uuid4().hex),
                _person(school, "student", left=_ago(29), first_name="Recent"),
                _person(school, "student", first_name="Staying"),
            )
            parent = _person(None, "parent_guardian", first_name="Bisi")
            both = _person(None, "parent_guardian", first_name="Tayo")
            teacher = _person(school, "teacher", left=_ago(31), first_name="Uche")
            new_leaver = _person(school, "teacher", left=_ago(5), first_name="Efe")
            people = [gone, recent, staying, parent, both, teacher, new_leaver]
            session.add_all(people)
            await session.flush()
            session.add_all(
                [
                    _link(school, gone, parent),
                    _link(school, gone, both),
                    _link(school, staying, both),
                    _consent(gone, parent),
                    SignalEvent(
                        student_id=gone.id,
                        session_id=uuid4(),
                        event_type="time_on_segment",
                        event_data={"duration": 30},
                    ),
                    Notification(
                        recipient_id=new_leaver.id,
                        recipient_role="teacher",
                        type="test",
                        title="Progress",
                        description="Halima Okonjo-Bright finished a lesson",
                        read=False,
                    ),
                ]
            )

        await service.apply_schedule(now=NOW)

        async with sessions() as session:
            held = {person.id: await session.get(User, person.id) for person in people}
            child = held[gone.id]
            assert (child.first_name, child.last_name) == ("Former", "Student")
            assert child.email is child.admission_number is child.date_of_birth is None
            # Not the erasure: that still comes at 180 days, on the same clock.
            assert child.retention_purged_at is None and child.retention_due_at > NOW
            assert child.school_id == school
            assert await session.scalar(
                select(func.count())
                .select_from(SignalEvent)
                .where(SignalEvent.student_id == gone.id)
            )
            for model, condition in (
                (StudentClassEnrollment, StudentClassEnrollment.student_id == gone.id),
                (Notification, Notification.recipient_id == new_leaver.id),
            ):
                assert (
                    await session.scalar(select(func.count()).select_from(model).where(condition))
                    == 0
                )
            for person in (recent, staying, both, new_leaver):
                assert held[person.id].anonymised_at is None
                assert held[person.id].first_name == person.first_name
            assert held[teacher.id].email is None and held[teacher.id].last_name == "Staff"
            assert held[parent.id].email is None and held[parent.id].last_name == "Parent"
            links = {
                link.parent_id: link
                for link in await session.scalars(
                    select(ParentLink).where(ParentLink.student_id == gone.id)
                )
            }
            assert links[parent.id].parent_name == "Former Parent"
            assert links[both.id].parent_contact == both.email
            kept = await session.scalar(select(KeptConsent).where(KeptConsent.child_id == gone.id))
            assert kept.child_name == "Halima Okonjo-Bright"
            assert kept.given_by_name == "Bisi Okonjo-Bright"

        with pytest.raises(RetentionPurgedError):
            await SqlAlchemyStudentRosterRepository(sessions).set_student_status(
                school, gone.id, active=True
            )

    scenario(work)


def test_consent_and_safety_outlive_the_erasure_by_their_own_twelve_months():
    async def work(sessions, service, storage, forms):
        async with sessions.begin() as session:
            school = await _school(session)
            child = _person(school, "student", left=_ago(200))
            parent = _person(None, "parent_guardian", first_name="Bisi")
            session.add_all([child, parent])
            await session.flush()
            form = f"consent/written/{child.id}/proof.pdf"
            session.add_all(
                [
                    _link(school, child, parent),
                    _consent(child, parent, evidence_storage_path=form),
                    _event(child, 210),
                    _event(child, 370),
                ]
            )

        await service.apply_schedule(now=NOW)
        await service.sweep(now=NOW)

        async def left():
            async with sessions() as session:
                return (
                    (await session.get(User, child.id)).retention_purged_at is not None,
                    len(
                        (
                            await session.scalars(
                                select(ConsentRecord).where(
                                    ConsentRecord.subject_user_id == child.id
                                )
                            )
                        ).all()
                    ),
                    (
                        await session.scalars(
                            select(KeptConsent).where(KeptConsent.child_id == child.id)
                        )
                    ).all(),
                    (
                        await session.scalars(
                            select(ContentSafetyEvent).where(
                                ContentSafetyEvent.student_id == child.id
                            )
                        )
                    ).all(),
                )

        erased, records, kept, events = await left()
        assert erased and records == 0
        assert [row.child_name for row in kept] == ["Halima Okonjo-Bright"]
        assert form not in forms.deleted and form not in storage.deleted
        # The one past twelve months went; the other stays, without their words.
        assert len(events) == 1 and events[0].review_material is None

        # Twelve months after the account closed, not after the erasure.
        await service.apply_schedule(now=NOW + timedelta(days=170))
        _, _, kept, events = await left()
        assert kept == [] and events == []
        assert form in forms.deleted

    scenario(work)


def test_a_sign_in_record_goes_after_twelve_months():
    async def work(sessions, service, storage, forms):
        old, new = uuid4().hex * 2, uuid4().hex * 2
        async with sessions.begin() as session:
            session.add_all(
                AuthLoginAttempt(
                    identity_digest=digest, ip_digest="0" * 64, succeeded=True, occurred_at=when
                )
                for digest, when in ((old, _ago(367)), (new, _ago(360)))
            )
        await service.apply_schedule(now=NOW)
        async with sessions() as session:
            assert list(
                await session.scalars(
                    select(AuthLoginAttempt.identity_digest).where(
                        AuthLoginAttempt.identity_digest.in_([old, new])
                    )
                )
            ) == [new]

    scenario(work)
