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


def test_s92_the_paper_form_notice_reaches_a_parent_with_no_account(me, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from nevo.consent import parent_notices
    from nevo.consent.worker import ConsentDeliveryWorker
    from nevo.db.models.account import School, User
    from nevo.db.models.consent import ConsentNotificationOutbox, ParentLink
    from nevo.domain.consent.vocabulary import ParentContactMethod

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]
    sent = []

    class Email:
        frontend_base_url = "https://app.nevo.test"

        async def send(self, *, to, subject, text, html):
            sent.append((to, subject, text))

    async def run(on):
        monkeypatch.setattr(parent_notices, "NOTICES_ON", on)
        async with sessions.begin() as session:
            school = School(
                name="S92",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s92-{tag}-{on}",
            )
            session.add(school)
            await session.flush()
            child = User(
                school_id=school.id,
                role="student",
                status="active",
                auth_method="pin",
                first_name="Kemi",
            )
            session.add(child)
            await session.flush()
            link = ParentLink(
                school_id=school.id,
                student_id=child.id,
                parent_name="Mr Obi",
                parent_contact=f"obi-{tag}@nevolearning-tests.com",
                contact_method=ParentContactMethod.EMAIL,
            )
            session.add(link)
            await session.flush()
            queued = await parent_notices.queue_written_notice(session, link=link)
            child_id = child.id
        async with sessions() as session:
            rows = list(
                await session.scalars(
                    select(ConsentNotificationOutbox).where(
                        ConsentNotificationOutbox.student_id == child_id
                    )
                )
            )
        while await ConsentDeliveryWorker(sessions=sessions, email=Email()).process_next():
            pass
        return queued, rows

    queued, rows = asyncio.run(run(False))
    assert queued is False and rows == []
    queued, rows = asyncio.run(run(True))
    assert queued is True and len(rows) == 1
    mine = [item for item in sent if item[0] == f"obi-{tag}@nevolearning-tests.com"]
    assert mine and mine[0][1] == parent_notices.WRITTEN_SUBJECT and "Kemi" in mine[0][2]


def _admin_app(sessions, user_id, role="senco_admin"):
    from fastapi import FastAPI

    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.product_admin import router
    from nevo.domain.auth.entities import AuthPrincipal
    from tests.integration.admin_services import wire_admin_services

    app = FastAPI()
    app.include_router(router)
    wire_admin_services(app, sessions)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role=role, session_id=uuid.uuid4()
    )
    return app


def _call(app, method, path, **kwargs):
    import httpx

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def test_s102_record_promotion_and_logo(me):  # noqa: F811
    from nevo.db.models.account import Class, ConsentRecord, School, StudentClassEnrollment, User
    from nevo.db.models.consent import ParentLink

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]

    async def seed():
        async with sessions.begin() as session:
            school = School(
                name="S102",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s102-{tag}",
                data_retention_days=90,
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                first_name="Grace",
                last_name="Admin",
                email=f"a-{tag}@nevolearning-tests.com",
            )
            parent = User(
                school_id=school.id,
                role="parent_guardian",
                status="active",
                auth_method="email_password",
                email=f"p-{tag}@nevolearning-tests.com",
            )
            kids = [
                User(school_id=school.id, role="student", status="active", auth_method="pin")
                for _ in range(3)
            ]
            year7, year8 = (
                Class(
                    school_id=school.id,
                    name=name,
                    normalised_name=name.lower(),
                    academic_session="2026/2027",
                )
                for name in ("Year 7", "Year 8")
            )
            session.add_all([admin, parent, *kids, year7, year8])
            await session.flush()
            session.add_all(
                StudentClassEnrollment(student_id=kid.id, class_id=year7.id) for kid in kids
            )
            link = ParentLink(
                school_id=school.id,
                student_id=kids[0].id,
                parent_id=parent.id,
                parent_name="Mrs Ade",
                parent_contact=parent.email,
                contact_method="email",
                account_created=True,
                added_by_user_id=admin.id,
            )
            session.add(link)
            from nevo.db.models.permission import Admin
            from nevo.domain.permissions.vocabulary import AdminAccessLevel

            session.add(
                Admin(user_id=admin.id, school_id=school.id, access_level=AdminAccessLevel.SENIOR)
            )
            await session.flush()
            for kind in ("data_processing", "cross_border_transfer"):
                session.add(
                    ConsentRecord(
                        subject_user_id=kids[0].id,
                        consent_holder_parent_link_id=link.id,
                        consent_type=kind,
                        status="confirmed",
                        confirmation_source="parent",
                        confirmed_via="digital",
                        confirmed_by_parent_id=parent.id,
                        confirmed_at=datetime.now(UTC),
                    )
                )
            return admin.id, [k.id for k in kids], year7.id, year8.id

    from datetime import UTC, datetime

    admin, kids, year7, year8 = asyncio.run(seed())
    app = _admin_app(sessions, admin)

    record = _call(app, "GET", f"/api/v1/students/{kids[0]}").json()
    assert record["retentionDays"] == 90 and record["deletionDueIfRemovedToday"]
    assert [c["className"] for c in record["classes"]] == ["Year 7"]
    assert record["classes"][0]["joinedAt"]
    (guardian,) = record["guardians"]
    assert guardian["consented"] is True and guardian["addedByName"] == "Grace Admin"

    held_back = kids[2]
    moved = _call(
        app,
        "POST",
        f"/api/v1/classes/{year7}/promotion",
        json={"toClassId": str(year8), "studentIds": [str(k) for k in kids[:2]]},
    )
    assert moved.status_code == 200, moved.text
    assert sorted(moved.json()["movedStudentIds"]) == sorted(str(k) for k in kids[:2])
    still = _call(app, "GET", f"/api/v1/students/{held_back}").json()
    assert [c["className"] for c in still["classes"]] == ["Year 7"]
    assert (
        _call(
            app, "POST", f"/api/v1/classes/{year7}/promotion", json={"toClassId": str(year7)}
        ).status_code
        == 409
    )

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    assert (
        _call(app, "PUT", "/api/v1/school/logo", files={"file": ("x.svg", b"<svg/>")}).status_code
        == 415
    )
    school = _call(app, "PUT", "/api/v1/school/logo", files={"file": ("x.png", png)})
    assert school.status_code == 200, school.text
    url = school.json()["logoUrl"]
    image = _call(app, "GET", url)
    assert image.status_code == 200 and image.content == png
    assert image.headers["content-type"] == "image/png"


def test_s102_the_invoice_prints_the_address_it_was_issued_to():
    from nevo.billing.address import address_lines

    assert address_lines(
        {
            "addressLine1": "12 Allen Avenue",
            "addressLine2": None,
            "city": "Ikeja",
            "region": "Lagos",
            "postalCode": None,
            "country": "Nigeria",
        }
    ) == ["12 Allen Avenue", "Ikeja Lagos", "Nigeria"]
    assert address_lines(None) == []


def _teacher_app(sessions, user_id, role="teacher"):
    from fastapi import FastAPI

    from nevo.api.application_attention import router as attention_router
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.frontend_unblockers import router as unblockers_router
    from nevo.api.paper_work import router as paper_router
    from nevo.attention_flags.wiring import build_attention_flag_detection_service
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    for router in (attention_router, unblockers_router, paper_router):
        app.include_router(router)
    app.state.attention_flag_detection_service = build_attention_flag_detection_service(
        sessions, gateway=None
    )

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role=role, session_id=uuid.uuid4()
    )
    return app


def test_s108_s112_s113_s123_teacher_reads(me):  # noqa: F811
    from datetime import UTC, datetime

    from sqlalchemy import select

    from nevo.db.models.account import User
    from nevo.db.models.attention_flag import AttentionFlag, InterventionRecommendation
    from nevo.db.models.permission import LearningSupportGrant

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]
    holder, plain, child, klass = _school_with_flagged_child(sessions, tag)

    async def seed():
        async with sessions.begin() as session:
            flag = await session.scalar(
                select(AttentionFlag).where(AttentionFlag.student_id == child)
            )
            session.add(
                InterventionRecommendation(
                    attention_flag_id=flag.id,
                    student_id=child,
                    recommendation_text="Try a shorter section first.",
                    generated_at=datetime.now(UTC),
                )
            )
            school_id = (await session.get(User, holder)).school_id
            outsider = User(
                school_id=school_id,
                role="teacher",
                status="active",
                auth_method="email_password",
                email=f"outsider-{tag}@nevolearning-tests.com",
                first_name="Outsider",
            )
            session.add(outsider)
            await session.flush()
            session.add(
                LearningSupportGrant(
                    school_id=school_id,
                    holder_user_id=outsider.id,
                    granted_by_user_id=holder,
                )
            )
            return outsider.id

    outsider = asyncio.run(seed())
    teacher = _teacher_app(sessions, plain)

    # S108: the class read names the child and says where acting leads.
    recommendations = _call(teacher, "GET", f"/api/v1/classes/{klass}/recommendations")
    assert recommendations.status_code == 200, recommendations.text
    row = recommendations.json()[0]
    assert row["studentFirstName"] == "Tunde" and row["studentLastName"] == "Ade"
    assert row["action"] == {
        "kind": "open_profile",
        "label": "Open Tunde's profile",
        "target": f"/teacher/students/{child}",
    }

    # S112: every child in the class, with null while not in a lesson.
    attention = _call(teacher, "GET", f"/api/v1/classes/{klass}/attention")
    assert attention.status_code == 200, attention.text
    assert attention.json() == [
        {
            "studentId": str(child),
            "firstName": "Tunde",
            "lastName": "Ade",
            "attention": None,
            "lessonId": None,
            "lessonTitle": None,
            "segmentTitle": None,
        }
    ]

    # S139: away in a lesson, the row says which lesson and which part.
    async def away_in_a_lesson():
        from datetime import timedelta

        from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
        from nevo.db.models.signal_event import LessonSession
        from nevo.domain.intelligence.vocabulary import ContentModality, LessonContentType

        async with sessions.begin() as session:
            school_id = (await session.get(User, holder)).school_id
            lesson = Lesson(
                school_id=school_id,
                created_by_user_id=plain,
                title="Fractions",
                source_type="pdf",
                status="completed",
            )
            session.add(lesson)
            await session.flush()
            run = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=plain, source_type="pdf"
            )
            session.add(run)
            await session.flush()
            part = LessonSegment(
                lesson_id=lesson.id,
                parse_run_id=run.id,
                segment_key="halves",
                sequence_order=1,
                content_type=LessonContentType.EXPLANATORY_TEXT,
                title="Halves and quarters",
                body="A half is two quarters.",
                available_modalities=[ContentModality.TEXT],
            )
            session.add(part)
            await session.flush()
            now = datetime.now(UTC)
            session.add(
                LessonSession(
                    id=uuid.uuid4(),
                    student_id=child,
                    lesson_id=lesson.id,
                    session_type="lesson",
                    started_at=now - timedelta(minutes=10),
                    delivery_state={
                        "attention": {
                            "open": {"segmentId": str(part.id), "awayAt": now.isoformat()}
                        }
                    },
                )
            )
            return lesson.id

    lesson_id = asyncio.run(away_in_a_lesson())
    row = _call(teacher, "GET", f"/api/v1/classes/{klass}/attention").json()[0]
    assert row["attention"]["state"] == "away"
    assert row["lessonId"] == str(lesson_id)
    assert row["lessonTitle"] == "Fractions"
    assert row["segmentTitle"] == "Halves and quarters"

    # S113: the teacher read of returned work, and the note write.
    lesson = uuid.uuid4()
    work = _call(teacher, "GET", f"/api/v1/students/{child}/lessons/{lesson}/paper-work")
    assert work.status_code == 200 and work.json() == []
    note = _call(
        teacher,
        "PUT",
        f"/api/v1/students/{child}/paper-work/{uuid.uuid4()}/note",
        json={"note": "Lovely working."},
    )
    assert note.status_code == 404

    # S123: a Learning Support holder who does not teach the child is refused
    # the teaching reads, though they still reach the child.
    holder_only = _teacher_app(sessions, outsider)
    for path in (
        f"/api/intelligence/recommendations/{child}",
        f"/api/v1/students/{child}/lessons/{lesson}/paper-work",
    ):
        refused = _call(holder_only, "GET", path)
        assert refused.status_code == 403, (path, refused.text)
        assert refused.json()["detail"]["code"] == "not_teaching_this_child"
    assert _call(teacher, "GET", f"/api/intelligence/recommendations/{child}").status_code == 200


def test_s110_s111_the_engine_reads_run_against_the_schema(me, monkeypatch):  # noqa: F811
    from nevo.api import insights
    from nevo.insights import teacher_lines

    _, _, sessions = me
    holder, _, _, klass = _school_with_flagged_child(sessions, uuid.uuid4().hex[:6])
    monkeypatch.setattr(teacher_lines, "TEACHER_LINES_ON", True)

    async def run():
        async with sessions() as session:
            return (
                await insights._good_to_know(session, holder),
                await insights.recent_format_on_material(session, uuid.uuid4(), klass),
            )

    # Nothing due and no sittings: no card, and too little to name a format.
    assert asyncio.run(run()) == (None, None)


def test_s99_notifications_filter_by_category_and_settings_show_each_roles_switches(me):  # noqa: F811
    from nevo.db.models.frontend_support import Notification

    _, _, sessions = me
    _, plain, _, _ = _school_with_flagged_child(sessions, uuid.uuid4().hex[:6])

    async def seed():
        async with sessions.begin() as session:
            for kind, category in (
                ("modality_shift", "attention"),
                ("teacher_replied", "messages"),
            ):
                session.add(
                    Notification(
                        recipient_id=plain,
                        recipient_role="teacher",
                        type=kind,
                        title=kind,
                        description=kind,
                        category=category,
                    )
                )

    asyncio.run(seed())
    teacher = _teacher_app(sessions, plain)
    filtered = _call(teacher, "GET", "/api/notifications", params={"category": "attention"})
    assert filtered.status_code == 200, filtered.text
    assert [row["type"] for row in filtered.json()["notifications"]] == ["modality_shift"]
    assert filtered.json()["total"] == 1
    both = _call(
        teacher,
        "GET",
        "/api/notifications",
        params=[("category", "attention"), ("category", "messages")],
    )
    assert both.json()["total"] == 2
    assert (
        _call(teacher, "GET", "/api/notifications", params={"category": "nope"}).status_code == 422
    )

    settings = _admin_app(sessions, plain, role="teacher")
    mine = _call(settings, "GET", "/api/v1/notification-preferences")
    assert mine.status_code == 200, mine.text
    assert [row["category"] for row in mine.json()] == [
        "attention",
        "weekly_summary",
        "messages",
        "safeguarding",
        "account",
    ]
    assert all(row["inApp"] and row["email"] for row in mine.json())
    assert _call(settings, "GET", "/api/v1/notification-preferences?scope=all").json() == []


def test_s136_checks_resolved_before_the_release_count_as_seen(me):  # noqa: F811
    import importlib.util
    from datetime import UTC, datetime
    from pathlib import Path

    from nevo.db.models.account import School, User
    from nevo.db.models.consent_assurance import AgeCheck
    from nevo.domain.consent.vocabulary import AgeCheckState

    path = Path("alembic/versions/20261217_0189_age_checks_seen_before_release.py")
    spec = importlib.util.spec_from_file_location("migration_0189", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]
    before = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    after = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S136",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"s136-{tag}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                email=f"a136-{tag}@nevolearning-tests.com",
            )
            children = [
                User(school_id=school.id, role="student", status="active", auth_method="pin")
                for _ in range(3)
            ]
            session.add_all([admin, *children])
            await session.flush()
            checks = [
                AgeCheck(
                    school_id=school.id,
                    student_id=children[0].id,
                    state=AgeCheckState.RESOLVED,
                    resolved_at=before,
                    resolved_by_user_id=admin.id,
                ),
                AgeCheck(
                    school_id=school.id,
                    student_id=children[1].id,
                    state=AgeCheckState.RESOLVED,
                    resolved_at=after,
                    resolved_by_user_id=admin.id,
                ),
                AgeCheck(school_id=school.id, student_id=children[2].id),
            ]
            session.add_all(checks)
            await session.flush()
            await session.execute(migration.BACKFILL)
            ids = [check.id for check in checks]
        async with sessions() as session:
            return [(await session.get(AgeCheck, item)).seen_at for item in ids]

    old, new, open_check = asyncio.run(run())
    assert old == before
    assert new is None and open_check is None


def test_s137_the_class_read_counts_children_reading_may_affect(me):  # noqa: F811
    from nevo.api.mastery import ConceptMasteryAggregateResponse
    from nevo.db.models.account import StudentClassEnrollment, User
    from nevo.db.models.frontend_support import Concept
    from nevo.db.models.mastery import StudentConceptMastery
    from nevo.mastery.repositories import SqlAlchemyMasteryRepository

    _, _, sessions = me
    tag = uuid.uuid4().hex[:6]
    _, _, first, klass = _school_with_flagged_child(sessions, tag)

    async def seed():
        async with sessions.begin() as session:
            school_id = (await session.get(User, first)).school_id
            others = [
                User(school_id=school_id, role="student", status="active", auth_method="pin")
                for _ in range(2)
            ]
            session.add_all(others)
            await session.flush()
            concept = Concept(name="Fractions", school_id=school_id)
            session.add(concept)
            await session.flush()
            # Flagged; a small gap; a big gap on too few practices.
            for child, understanding, reading, practice in (
                (first, 0.8, 0.5, 3),
                (others[0].id, 0.6, 0.55, 5),
                (others[1].id, 0.9, 0.4, 2),
            ):
                if child != first:
                    session.add(StudentClassEnrollment(student_id=child, class_id=klass))
                session.add(
                    StudentConceptMastery(
                        student_id=child,
                        concept_id=concept.id,
                        mastery_probability_concept=understanding,
                        mastery_probability_reading=reading,
                        practice_count=practice,
                    )
                )

    asyncio.run(seed())
    (row,) = asyncio.run(SqlAlchemyMasteryRepository(sessions).class_mastery(klass))
    assert (row.student_count, row.reading_may_affect_count) == (3, 1)
    body = ConceptMasteryAggregateResponse.from_aggregate(row).model_dump(by_alias=True)
    assert body["readingMayAffectCount"] == 1 and body["readingMayAffect"] is True
