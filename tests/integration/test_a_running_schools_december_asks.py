"""Yinka's asks of 18 and 22 December for a school that is already running."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from tests.integration.test_me_identity import URL
from tests.integration.test_onboarding_corrections_and_history import _app, _call, _school

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _run(sessions, work):
    async def go():
        async with sessions.begin() as session:
            return await work(session)

    return asyncio.run(go())


def _person(school_id, role, first_name, **values):
    from nevo.db.models.account import User

    return User(
        school_id=school_id,
        role=role,
        status="active",
        auth_method="email_password",
        first_name=first_name,
        email=f"p-{uuid.uuid4().hex[:8]}@nevolearning-tests.com",
        **values,
    )


FILE = (
    b"first_name,last_name,class,date_of_birth,admission_number,guardian_email\n"
    b"Amara,Okafor,jss  2a,2015-04-23,ADM001,ngozi@example.com\n"
    b"Tunde,Bello,JSS 9Z,2015-06-02,ADM002,bisi@example.com\n"
    b"Chidi,Eze,JSS 2A,2014-11-30,TAKEN1,uche@example.com\n"
    b"Dayo,,JSS 2A,2014-11-30,ADM004,dayo@example.com\n"
    b"Efe,Ojo,JSS 2A,2099-11-30,ADM005,efe@example.com\n"
    b"Femi,Ade,JSS 2A,2014-11-30,ADM006,not-an-address\n"
)


def test_a_file_is_read_for_a_running_school_and_nothing_is_created(me):
    from sqlalchemy import func, select

    from nevo.db.models.account import Class, User

    _, _, sessions = me
    admin_id = _school(sessions)

    async def seed(session):
        admin = await session.get(User, admin_id)
        school_class = Class(school_id=admin.school_id, name="JSS 2A", academic_session="2026/2027")
        taken = _person(admin.school_id, "student", "Uche", admission_number="taken1")
        session.add_all([school_class, taken])
        await session.flush()
        return admin.school_id, school_class.id

    school_id, class_id = _run(sessions, seed)

    async def head_count(session):
        return await session.scalar(select(func.count(User.id)).where(User.school_id == school_id))

    before = _run(sessions, head_count)
    read = _call(
        _app(sessions, admin_id),
        "POST",
        "/api/v1/students/bulk/read",
        files={"file": ("pupils.csv", FILE, "text/csv")},
    )
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["fileName"] == "pupils.csv"
    [clean] = body["rows"]
    assert (clean["rowNumber"], clean["classId"], clean["className"]) == (
        2,
        str(class_id),
        "JSS 2A",
    )
    assert {row["rowNumber"]: row["field"] for row in body["rejected"]} == {
        3: "class",
        4: "admission_number",
        5: "last_name",
        6: "date_of_birth",
        7: "guardian_email",
    }
    assert _run(sessions, head_count) == before


def test_a_class_says_who_taught_it_and_who_changed_that(me):
    from nevo.db.models.account import Class, User
    from nevo.db.models.teacher_assignment import TeacherClassAssignment
    from nevo.teacher_assignments.repositories import SqlAlchemyTeacherAssignmentRepository

    _, _, sessions = me
    admin_id = _school(sessions)

    async def seed(session):
        admin = await session.get(User, admin_id)
        teacher = _person(admin.school_id, "teacher", "Tolu")
        school_class = Class(school_id=admin.school_id, name="JSS 2A", academic_session="2026/2027")
        session.add_all([teacher, school_class])
        await session.flush()
        return admin.school_id, teacher.id, school_class.id

    school_id, teacher_id, class_id = _run(sessions, seed)

    async def give_and_end():
        async with sessions.begin() as session:
            given = TeacherClassAssignment(
                school_id=school_id,
                teacher_id=teacher_id,
                class_id=class_id,
                role="primary",
                source="manual",
                assigned_by_user_id=admin_id,
            )
            session.add(given)
        await SqlAlchemyTeacherAssignmentRepository(sessions).remove(
            school_id=school_id,
            assignment_id=given.id,
            removed_at=datetime.now(UTC),
            removed_by_user_id=admin_id,
        )

    asyncio.run(give_and_end())
    app = _app(sessions, admin_id)
    of_class = _call(app, "GET", f"/api/v1/classes/{class_id}/teaching-history")
    assert of_class.status_code == 200, of_class.text
    [entry] = of_class.json()
    assert entry["teacherId"] == str(teacher_id) and entry["teacherName"].startswith("Tolu")
    assert entry["assignedByName"].startswith("Ada") and entry["removedByName"].startswith("Ada")
    assert entry["current"] is False and entry["source"] == "manual"
    of_teacher = _call(app, "GET", f"/api/v1/teachers/{teacher_id}/teaching-history")
    assert of_teacher.json() == [entry]
    elsewhere = _call(app, "GET", f"/api/v1/classes/{uuid.uuid4()}/teaching-history")
    assert elsewhere.status_code == 404


def test_a_transfer_sent_again_after_a_return_is_a_new_report(me):
    """S185, the whole round: report, confirm, returned, the same reference again."""

    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.account import User
    from nevo.db.models.billing import Invoice
    from nevo.domain.billing.vocabulary import PricingCurrency
    from nevo.payments.repositories import SqlAlchemyPaymentRepository

    _, _, sessions = me
    admin_id = _school(sessions)

    async def seed(session):
        admin = await session.get(User, admin_id)
        invoice = Invoice(
            invoice_number=f"NEVO-RET-{uuid.uuid4().hex[:6]}",
            school_id=admin.school_id,
            issued_at=date.today(),
            amount=Decimal("1000.00"),
            status="pending",
            due_at=date.today() + timedelta(days=14),
            pdf_url="invoices/x.pdf",
        )
        session.add(invoice)
        await session.flush()
        return admin.school_id, invoice.id

    school_id, invoice_id = _run(sessions, seed)
    ref = f"GTB/{invoice_id}"

    async def round_trip():
        billing = SqlAlchemyBillingRepository(sessions)
        payments = SqlAlchemyPaymentRepository(sessions)
        named = {"school_id": school_id, "invoice_id": invoice_id, "bank_reference": ref}

        async def confirm():
            _, paid = await payments.record_manual_settlement(
                **named,
                reference=f"nevo-{uuid.uuid4().hex[:10]}",
                amount=Decimal("1000.00"),
                currency=PricingCurrency.NGN,
                confirmed_by_user_id=admin_id,
                confirmed_at=datetime.now(UTC),
            )
            await billing.confirm_transfer_report(**named)
            return paid

        async def send_back():
            return await payments.reverse_payment(
                school_id=school_id, invoice_id=invoice_id, reason="returned"
            )

        first = await billing.report_manual_transfer(**named, actor_user_id=admin_id)
        pressed_twice = await billing.report_manual_transfer(**named, actor_user_id=admin_id)
        assert pressed_twice.transaction_id == first.transaction_id
        assert await confirm() is True
        assert (await send_back()).already_reversed is False
        assert await send_back() is None  # nothing settled is left to send back
        [returned] = await billing.transfer_reports(school_id)
        assert returned.returned_at is not None and returned.reported_at is not None

        second = await billing.report_manual_transfer(**named, actor_user_id=admin_id)
        assert second.transaction_id != first.transaction_id and second.returned_at is None
        assert await confirm() is True  # the same bank reference pays it again
        reports = await billing.transfer_reports(school_id)
        return [(item.status.value, item.returned_at is None) for item in reports]

    assert sorted(asyncio.run(round_trip())) == [("success", False), ("success", True)]


def test_the_last_three_switches_follow_who_is_sent_them(me):
    """S182: a bursar is sent none of the three, a Learning Support holder both of theirs."""

    from nevo.db.models.account import User
    from nevo.db.models.permission import Admin, AdminScopeAssignment, LearningSupportGrant
    from nevo.domain.accounts.vocabulary import NotificationCategory
    from nevo.domain.permissions.vocabulary import PermissionScope
    from nevo.notifications.admin_recipients import admin_receives

    _, _, sessions = me
    senco_id = _school(sessions)

    async def seed(session):
        senco = await session.get(User, senco_id)
        bursar, registrar = (
            _person(senco.school_id, "other_admin", name) for name in ("Bola", "Rita")
        )
        session.add_all([bursar, registrar])
        await session.flush()
        for person, scope in (
            (bursar, PermissionScope.BILLING),
            (registrar, PermissionScope.ROSTER),
        ):
            admin = Admin(school_id=senco.school_id, user_id=person.id)
            session.add(admin)
            await session.flush()
            session.add(AdminScopeAssignment(admin_id=admin.id, scope=scope))
        session.add(
            LearningSupportGrant(
                school_id=senco.school_id, holder_user_id=senco.id, granted_by_user_id=senco.id
            )
        )
        return senco.school_id, bursar.id, registrar.id

    school_id, bursar_id, registrar_id = _run(sessions, seed)

    async def switches():
        async with sessions() as session:
            return {
                (name, category.value): await admin_receives(
                    session, school_id=school_id, user_id=user_id, category=category
                )
                for name, user_id in (
                    ("senco", senco_id),
                    ("bursar", bursar_id),
                    ("registrar", registrar_id),
                )
                for category in (
                    NotificationCategory.ATTENTION,
                    NotificationCategory.MESSAGES,
                    NotificationCategory.SAFEGUARDING,
                )
            }

    got = asyncio.run(switches())
    assert not any(on for (name, _), on in got.items() if name == "bursar")
    assert got["registrar", "messages"] is True
    assert got["registrar", "safeguarding"] is False
    assert got["senco", "attention"] is True and got["senco", "safeguarding"] is True
