"""The 8 Dec school asks fixed in one pass (S66 and the rest of the quick ones)."""

import asyncio
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from tests.integration.test_me_identity import URL, me  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def test_s66_a_past_invoice_keeps_the_name_it_was_issued_under(me):  # noqa: F811
    from nevo.billing.repositories import SqlAlchemyBillingRepository
    from nevo.db.models.account import School
    from nevo.db.models.billing import Invoice

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="Old Name College",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s66-{tag}",
            )
            session.add(school)
            await session.flush()
            session.add(
                Invoice(
                    invoice_number=f"S66-{tag}",
                    school_id=school.id,
                    issued_at=date.today(),
                    amount=Decimal("10.00"),
                    status="pending",
                    due_at=date.today() + timedelta(days=14),
                    pdf_url="/x.pdf",
                    school_name_at_issue=school.name,
                )
            )
            school_id = school.id
        async with sessions.begin() as session:
            (await session.get(School, school_id)).name = "New Name College"
        repository = SqlAlchemyBillingRepository(sessions)
        return await repository.invoice_pdf_record(school_id=school_id, invoice_number=f"S66-{tag}")

    record = asyncio.run(run())
    assert record.school_name == "Old Name College"


def test_s67_a_pending_request_names_the_guardian_it_went_to(me):  # noqa: F811
    from datetime import UTC, datetime

    from nevo.consent.summary import student_consent_summaries
    from nevo.db.models.account import School, User
    from nevo.db.models.consent import ConsentInvitation, ConsentNotificationOutbox, ParentLink
    from nevo.domain.consent.vocabulary import ParentContactMethod

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S67",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s67-{tag}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="other_admin",
                status="active",
                auth_method="email_password",
                email=f"a-{tag}@nevolearning-tests.com",
                first_name="Ada",
            )
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Tunde",
            )
            session.add_all([admin, child])
            await session.flush()
            link = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_name="Mrs Bello",
                parent_contact=f"p-{tag}@nevolearning-tests.com",
                contact_method=ParentContactMethod.EMAIL,
            )
            session.add(link)
            await session.flush()
            invitation = ConsentInvitation(
                parent_link_id=link.id,
                school_id=school.id,
                student_id=child.id,
                token_digest=uuid.uuid4().hex + uuid.uuid4().hex,
                requested_by_user_id=admin.id,
                created_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(days=30),
            )
            session.add(invitation)
            await session.flush()
            session.add(
                ConsentNotificationOutbox(
                    invitation_id=invitation.id,
                    contact_method=ParentContactMethod.EMAIL,
                    destination=link.parent_contact,
                    consent_url="https://x",
                )
            )
            await session.flush()
            summaries = await student_consent_summaries(session, [child.id])
            return summaries[child.id], link.id

    summary, link_id = asyncio.run(run())
    assert summary.actor_name == "Ada"
    assert summary.recipient_name == "Mrs Bello"
    assert summary.recipient_parent_link_id == link_id


def _school_with_flagged_child(sessions, tag):
    from datetime import UTC, datetime

    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.attention_flag import AttentionFlag
    from nevo.db.models.permission import LearningSupportGrant
    from nevo.db.models.teacher_assignment import TeacherClassAssignment
    from nevo.domain.attention_flags.vocabulary import AttentionFlagType
    from nevo.domain.teacher_assignments.vocabulary import TeacherAssignmentRole

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S103",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s103-{tag}",
            )
            session.add(school)
            await session.flush()

            def teacher(name):
                return User(
                    school_id=school.id,
                    role="teacher",
                    status="active",
                    auth_method="email_password",
                    email=f"{name}-{tag}@nevolearning-tests.com",
                    first_name=name,
                )

            holder, plain = teacher("holder"), teacher("plain")
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Tunde",
                last_name="Ade",
            )
            klass = Class(
                school_id=school.id,
                name="JSS 1A",
                normalised_name="jss 1a",
                academic_session="2026/2027",
            )
            session.add_all([holder, plain, child, klass])
            await session.flush()
            session.add_all(
                [
                    StudentClassEnrollment(student_id=child.id, class_id=klass.id),
                    *[
                        TeacherClassAssignment(
                            school_id=school.id,
                            teacher_id=t.id,
                            class_id=klass.id,
                            role=r,
                        )
                        for t, r in (
                            (holder, TeacherAssignmentRole.PRIMARY),
                            (plain, TeacherAssignmentRole.CO_TEACHER),
                        )
                    ],
                    LearningSupportGrant(
                        school_id=school.id,
                        holder_user_id=holder.id,
                        granted_by_user_id=holder.id,
                    ),
                    AttentionFlag(
                        student_id=child.id,
                        flag_type=AttentionFlagType.SUDDEN_CHANGE,
                        description="x",
                        generated_at=datetime.now(UTC),
                    ),
                ]
            )
            return holder.id, plain.id, child.id, klass.id

    return asyncio.run(run())


def test_s103_the_digest_links_each_teacher_to_a_page_they_can_open(me):  # noqa: F811
    from sqlalchemy import select

    from nevo.db.models.frontend_support import Notification
    from nevo.notifications.digests import send_attention_digests

    _, _, sessions = me
    holder, plain, _, _ = _school_with_flagged_child(sessions, uuid.uuid4().hex[:6])
    asyncio.run(send_attention_digests(sessions))

    async def links():
        async with sessions() as session:
            rows = await session.execute(
                select(Notification.recipient_id, Notification.navigates_to).where(
                    Notification.recipient_id.in_([holder, plain])
                )
            )
            return dict(rows.all())

    assert asyncio.run(links()) == {
        holder: "/teacher/learning-support",
        plain: "/teacher/classes",
    }


def test_s104_s105_flags_name_the_child_and_class_and_say_their_window(me):  # noqa: F811
    import httpx
    from fastapi import FastAPI

    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.frontend_unblockers import router
    from nevo.domain.auth.entities import AuthPrincipal

    _, _, sessions = me
    holder, _, child, klass = _school_with_flagged_child(sessions, uuid.uuid4().hex[:6])
    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=holder, role="teacher", session_id=uuid.uuid4()
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(f"/api/intelligence/flags?studentId={child}&windowDays=7")

    response = asyncio.run(run())
    assert response.status_code == 200, response.text
    (flag,) = response.json()
    assert flag["studentFirstName"] == "Tunde" and flag["studentLastName"] == "Ade"
    assert flag["classId"] == str(klass) and flag["className"] == "JSS 1A"
    assert response.headers["X-Window-Start"] < response.headers["X-Window-End"]


def test_s126_s127_opening_the_record_marks_the_check_seen_and_the_date_is_the_schools(me):  # noqa: F811
    from datetime import UTC, datetime

    from nevo.api.product_admin import _mark_resolved_date_checks_seen
    from nevo.db.models.account import School, User
    from nevo.db.models.consent_assurance import AgeCheck
    from nevo.domain.consent.vocabulary import AgeCheckState

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S126",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s126-{tag}",
                data_retention_days=60,
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                email=f"a-{tag}@nevolearning-tests.com",
            )
            child = User(school_id=school.id, role="student", status="active", auth_method="pin")
            session.add_all([admin, child])
            await session.flush()
            check = AgeCheck(
                school_id=school.id,
                student_id=child.id,
                state=AgeCheckState.RESOLVED,
                resolved_at=datetime.now(UTC),
                resolved_by_user_id=admin.id,
            )
            session.add(check)
            await session.flush()
            ids = check.id, child.id, admin.id
        async with sessions() as session:
            await _mark_resolved_date_checks_seen(session, ids[1], ids[2])
        async with sessions.begin() as session:
            seen = await session.get(AgeCheck, ids[0])
            child = await session.get(User, ids[1])
            child.status = "deactivated"
            child.deactivated_at = datetime.now(UTC)
        async with sessions() as session:
            child = await session.get(User, ids[1])
            return seen.seen_at, seen.seen_by_user_id, ids[2], child

    seen_at, seen_by, admin_id, child = asyncio.run(run())
    assert seen_at is not None and seen_by == admin_id
    # The trigger sets the deletion date from the school's own 60 days.
    assert (child.retention_due_at - child.purpose_ended_at).days == 60
