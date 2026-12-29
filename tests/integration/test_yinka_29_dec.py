"""Yinka's asks of 28 and 29 December that need a database: S202, S203, S205, S211."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


async def _school(session, **extra):
    from nevo.db.models.account import School

    tag = uuid.uuid4().hex[:10]
    school = School(name="29 Dec", school_code=tag.upper(), school_url_slug=f"d29-{tag}", **extra)
    session.add(school)
    await session.flush()
    return school


def _person(school, role, **extra):
    from nevo.db.models.account import User

    return User(
        school_id=school.id,
        role=role,
        status="active",
        auth_method="email_password",
        first_name="Ada",
        last_name="Obi",
        email=f"{uuid.uuid4().hex[:10]}@nevolearning-tests.com",
        **extra,
    )


def test_a_class_sharing_an_address_is_not_stopped_by_five_misses(me, monkeypatch):
    """S211: five for one ID, thirty for one address, counted apart."""

    from nevo.api import student_entry as entry

    _, _, sessions = me
    tag = uuid.uuid4().hex

    async def run():
        async with sessions() as session:
            for child in range(29):
                await entry._throttle(session, f"{tag}-{child}", f"ip-{tag}", f"s-{tag}")
                await entry._record(
                    session, f"{tag}-{child}", f"ip-{tag}", f"s-{tag}", succeeded=False
                )
            await entry._throttle(session, f"{tag}-new", f"ip-{tag}", f"s-{tag}")
            for _ in range(5):
                await entry._record(
                    session, f"{tag}-one", f"ip2-{tag}", f"s2-{tag}", succeeded=False
                )
            with pytest.raises(HTTPException) as one:
                await entry._throttle(session, f"{tag}-one", f"ip3-{tag}", f"s3-{tag}")
            await entry._record(session, f"{tag}-30", f"ip-{tag}", f"s-{tag}", succeeded=False)
            with pytest.raises(HTTPException) as address:
                await entry._throttle(session, f"{tag}-new", f"ip-{tag}", f"s4-{tag}")
            return one.value.status_code, address.value.status_code

    assert asyncio.run(run()) == (429, 429)


def test_an_address_is_never_stored_as_a_plain_hash(monkeypatch):
    import hashlib

    from nevo.auth.individual import ip_identity, verify_identity

    for letter, name in zip("abc", ("PASSWORD", "PIN", "SESSION"), strict=True):
        monkeypatch.setenv(f"AUTH_{name}_PEPPER", letter * 40)
    address = "102.89.1.1"
    assert ip_identity(address) != hashlib.sha256(f"ip:{address}".encode()).hexdigest()
    assert ip_identity(address) != ip_identity("102.89.1.2")
    monkeypatch.setenv("AUTH_SESSION_PEPPER", "z" * 40)
    changed = verify_identity("a@b.c")
    monkeypatch.setenv("AUTH_SESSION_PEPPER", "y" * 40)
    assert changed != verify_identity("a@b.c")


async def _lapsed(session, *, deleted=False):
    from nevo.consent.expiry import contact_digest
    from nevo.db.models.consent_assurance import ConsentRefusal

    school = await _school(session)
    admin, child = _person(school, "senco_admin"), _person(school, "student")
    session.add_all([admin, child])
    await session.flush()
    contact = f"{uuid.uuid4().hex[:8]}@nevolearning-tests.com"
    now = datetime.now(UTC)
    session.add(
        ConsentRefusal(
            school_id=school.id,
            student_id=child.id,
            contact_digest=contact_digest(contact),
            reason="no_response",
            recorded_at=now - timedelta(days=31),
            roster_deleted_at=now if deleted else None,
        )
    )
    return SimpleNamespace(school=school.id, admin=admin.id, child=child.id, contact=contact)


@pytest.mark.parametrize("deleted", [False, True])
def test_a_link_nobody_answered_can_be_sent_again_until_the_entry_goes(me, deleted):
    """S205."""

    from nevo.consent.expiry import already_refused

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            ids = await _lapsed(session, deleted=deleted)
            await session.flush()
            return await already_refused(session, student_id=ids.child, parent_contact=ids.contact)

    assert asyncio.run(run()) is deleted


def test_asking_again_keeps_the_child_on_the_roster(me):
    from nevo.consent.expiry import ConsentExpiryService, forget_unanswered
    from nevo.db.models.account import User
    from nevo.db.models.consent import ConsentInvitation, ParentLink
    from nevo.db.models.consent_assurance import ConsentRefusal

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            asked_again, mother_asked, left = [await _lapsed(session) for _ in range(3)]
            await session.flush()
            await forget_unanswered(
                session, student_id=asked_again.child, parent_contact=asked_again.contact
            )
            # The father's link lapsed, and the mother holds one she can answer.
            link = ParentLink(
                school_id=mother_asked.school,
                student_id=mother_asked.child,
                parent_name="Ngozi",
                parent_contact=f"{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
                contact_method="email",
            )
            session.add(link)
            await session.flush()
            session.add(
                ConsentInvitation(
                    school_id=mother_asked.school,
                    student_id=mother_asked.child,
                    parent_link_id=link.id,
                    requested_by_user_id=mother_asked.admin,
                    token_digest=uuid.uuid4().hex * 2,
                    created_at=datetime.now(UTC),
                    expires_at=datetime.now(UTC) + timedelta(days=10),
                )
            )
        await ConsentExpiryService(sessions).sweep()
        async with sessions() as session:
            kept = [
                (await session.get(User, ids.child)).anonymised_at is None
                for ids in (asked_again, mother_asked, left)
            ]
            gone = await session.scalar(
                select(ConsentRefusal.id).where(ConsentRefusal.student_id == asked_again.child)
            )
            return kept, gone

    assert asyncio.run(run()) == ([True, True, False], None)


@pytest.mark.parametrize(("valid_until", "printed"), [(None, "PO-77"), (date(2026, 1, 1), None)])
def test_an_invoice_carries_the_schools_own_references(me, valid_until, printed):
    """S203: a purchase order that had run out when it was issued is left off."""

    from decimal import Decimal

    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.billing import Invoice

    _, _, sessions = me

    async def run():
        async with sessions.begin() as session:
            school = await _school(
                session,
                purchase_order_number="PO-77",
                purchase_order_valid_until=valid_until,
                tax_identification_number="TIN-1",
            )
            number = f"D29-{uuid.uuid4().hex[:8]}"
            session.add(
                Invoice(
                    invoice_number=number,
                    school_id=school.id,
                    issued_at=date(2026, 12, 29),
                    due_at=date(2027, 1, 28),
                    amount=Decimal("10.00"),
                    status="pending",
                    pdf_url="/x.pdf",
                )
            )
            school_id = school.id
        return await SqlAlchemyBillingRepository(sessions).invoice_pdf_record(
            school_id=school_id, invoice_number=number
        )

    record = asyncio.run(run())
    assert record.purchase_order_number == printed
    assert record.tax_identification_number == "TIN-1"


def test_the_staff_list_counts_classes_and_sessions_apart(me):
    """S210: joined, they multiplied, and took 5.7 s on the live database."""

    from nevo.db.models.auth import AuthSession
    from nevo.teacher_directory.repositories import SqlAlchemyTeacherDirectoryRepository

    _, _, sessions = me
    latest = datetime.now(UTC).replace(microsecond=0)

    async def run():
        async with sessions.begin() as session:
            school = await _school(session)
            teacher = _person(school, "teacher")
            session.add(teacher)
            await session.flush()
            for days in range(3):
                seen = latest - timedelta(days=days)
                session.add(
                    AuthSession(
                        user_id=teacher.id,
                        role="teacher",
                        token_digest=uuid.uuid4().hex * 2,
                        created_at=seen,
                        last_seen_at=seen,
                        expires_at=seen + timedelta(hours=1),
                        revoked_at=seen,
                        revocation_reason="expired",
                    )
                )
            school_id = school.id
        return await SqlAlchemyTeacherDirectoryRepository(sessions).list_teachers(
            school_id, search="ada"
        )

    (teacher,) = asyncio.run(run())
    assert (teacher.class_count, teacher.last_active_at) == (0, latest)


def test_a_learner_reaches_what_they_agreed_to_through_the_guard():
    """S200: the guard refused the route before it ran."""

    from nevo.api.account_scope import RouteAudience, audience_for

    assert audience_for("GET", "/api/v1/agreements/me") is RouteAudience.SHARED


def test_a_job_keeps_its_lock_on_one_connection(me):
    """The release reached another connection and the lock stayed held."""

    from nevo.ops.jobs import ScheduledJob, ScheduledJobRunner

    _, _, sessions = me
    ran = []

    async def work():
        # Takes the connection a commit would have handed back.
        async with sessions() as other:
            await other.execute(select(1))
            ran.append(1)
        return "done"

    async def run():
        job = ScheduledJob(name=f"t-{uuid.uuid4().hex[:8]}", interval=timedelta(0), run=work)
        runner = ScheduledJobRunner(sessions=sessions, jobs=(job,))
        return [await runner.run_job(job, force=True) for _ in range(3)]

    assert asyncio.run(run()) == ["done"] * 3 and len(ran) == 3
