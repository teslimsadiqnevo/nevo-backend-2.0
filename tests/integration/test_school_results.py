"""External marks stay scoped, auditable, and separate from current mastery."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from nevo.api.auth import authenticated_principal
from nevo.api.school_results import router
from nevo.db.models.account import Class, School, StudentClassEnrollment, User
from nevo.db.models.frontend_support import Concept
from nevo.db.models.mastery import StudentConceptLevelMastery
from nevo.db.models.permission import Admin, AdminScopeAssignment
from nevo.db.models.retention import LearnerPurgeReceipt
from nevo.db.models.school_results import (
    SchoolAssessmentResult,
    SchoolAssessmentResultRevision,
)
from nevo.db.models.teacher_assignment import TeacherClassAssignment
from nevo.domain.auth.entities import AuthPrincipal
from nevo.permissions.repositories import SqlAlchemyPermissionRepository
from nevo.permissions.service import PermissionService
from nevo.school_results.service import build_school_results_report

URL = os.getenv("NEVO_RUNTIME_TEST_DATABASE_URL", "")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable runtime database required"),
]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def school_results():
    if not URL:
        pytest.skip("Disposable runtime database required")
    parsed = make_url(URL)
    assert parsed.host in {"localhost", "127.0.0.1"}
    assert parsed.database == "nevo_adaptation_tests"
    engine = create_async_engine(URL, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    ids = {name: uuid4() for name in ("school", "class", "teacher", "other_teacher", "concept")}
    students = [uuid4() for _ in range(6)]
    outsider = uuid4()

    async def seed():
        async with sessions.begin() as session:
            session.add(
                School(
                    id=ids["school"],
                    name="External results test school",
                    school_code=uuid4().hex[:8],
                    school_url_slug=uuid4().hex,
                    auth_method="email_password",
                    synthetic=False,
                )
            )
            await session.flush()
            session.add(Class(id=ids["class"], school_id=ids["school"], name="Results class"))
            session.add_all(
                [
                    User(
                        id=ids[key],
                        school_id=ids["school"],
                        role="teacher",
                        status="active",
                        auth_method="email_password",
                        first_name=key,
                    )
                    for key in ("teacher", "other_teacher")
                ]
            )
            session.add_all(
                [
                    User(
                        id=student,
                        school_id=ids["school"],
                        role="student",
                        status="active",
                        auth_method="pin",
                        first_name="Test learner",
                        synthetic=False,
                    )
                    for student in [*students, outsider]
                ]
            )
            await session.flush()
            session.add_all(
                [
                    StudentClassEnrollment(class_id=ids["class"], student_id=student)
                    for student in students
                ]
            )
            session.add(
                TeacherClassAssignment(
                    school_id=ids["school"],
                    teacher_id=ids["teacher"],
                    class_id=ids["class"],
                    role="primary",
                    source="manual",
                )
            )
            session.add(
                Concept(
                    id=ids["concept"], school_id=ids["school"], name="Fractions", subject="Maths"
                )
            )
            for student in students:
                session.add(
                    StudentConceptLevelMastery(
                        student_id=student,
                        concept_id=ids["concept"],
                        mastery_level="knowledge",
                        mastery_probability=0.8,
                        practice_count=3,
                        independent_pass_count=2,
                        supported_pass_count=0,
                    )
                )

    run(seed())
    principal = {"value": AuthPrincipal(user_id=ids["teacher"], role="teacher", session_id=uuid4())}
    app = FastAPI()
    app.state.db_sessions = sessions
    app.state.permission_service = PermissionService(
        repository=SqlAlchemyPermissionRepository(sessions),
        invitation_tokens=SimpleNamespace(),
        password_hasher=SimpleNamespace(),
    )
    app.dependency_overrides[authenticated_principal] = lambda: principal["value"]
    app.include_router(router)
    with TestClient(app) as client:
        yield SimpleNamespace(
            http=client,
            sessions=sessions,
            ids=ids,
            students=students,
            outsider=outsider,
            principal=principal,
        )
    run(engine.dispose())


def definition(fixture, **changes):
    return {
        "clientAssessmentId": str(uuid4()),
        "classId": str(fixture.ids["class"]),
        "title": "School term examination",
        "academicPeriod": "2026 first term",
        "subject": "Maths",
        "maxMark": "100",
        "scale": "marks",
        "periodStart": "2026-09-01",
        "periodEnd": "2026-12-31",
        "assessedOn": "2026-12-15",
        "provenance": "School examination register, approved by the class teacher",
        "conceptIds": [str(fixture.ids["concept"])],
        **changes,
    }


def create(fixture, **changes):
    response = fixture.http.post("/api/v1/school-assessments", json=definition(fixture, **changes))
    assert response.status_code == 201, response.text
    return response.json()["id"]


def put(fixture, assessment, results, **changes):
    return fixture.http.put(
        f"/api/v1/school-assessments/{assessment}/results",
        json={"results": results, **changes},
    )


def mark(student, value="65", **changes):
    return {"studentId": str(student), "status": "scored", "mark": value, **changes}


def report(fixture):
    async def read():
        async with fixture.sessions() as session:
            return await build_school_results_report(
                session,
                since=datetime(2026, 12, 1, tzinfo=UTC),
                until=datetime(2027, 1, 1, tzinfo=UTC),
                school_id=fixture.ids["school"],
            )

    return run(read())


def test_definition_retry_is_idempotent_and_conflicting_reuse_is_rejected(school_results):
    body = definition(school_results)
    first = school_results.http.post("/api/v1/school-assessments", json=body)
    repeated = school_results.http.post("/api/v1/school-assessments", json=body)
    assert first.status_code == repeated.status_code == 201
    assert first.json()["id"] == repeated.json()["id"]
    conflict = school_results.http.post(
        "/api/v1/school-assessments", json={**body, "maxMark": "50"}
    )
    assert conflict.status_code == 409


def test_external_marks_current_mastery_and_absence_are_distinct(school_results):
    assessment = create(school_results)
    scored, absent = school_results.students[:2]
    response = put(
        school_results,
        assessment,
        [
            mark(scored, "42.5"),
            {"studentId": str(absent), "status": "absent"},
        ],
    )
    assert response.status_code == 200, response.text
    body = school_results.http.get(f"/api/v1/school-assessments/{assessment}/results").json()
    by_student = {row["studentId"]: row for row in body["results"]}
    assert by_student[str(scored)]["mark"] == "42.500"
    assert by_student[str(absent)]["mark"] is None
    assert by_student[str(absent)]["status"] == "absent"
    assert body["comparisonBasis"] == "current_mastery_not_assessment_date"
    assert by_student[str(scored)]["mastery"][0]["levels"]["knowing_and_understanding"] == "reached"
    assert "Probability" not in str(body)


def test_correction_requires_revision_and_reason_and_preserves_audit(school_results):
    assessment = create(school_results)
    student = school_results.students[0]
    assert put(school_results, assessment, [mark(student)]).status_code == 200
    assert put(school_results, assessment, [mark(student)]).status_code == 200
    assert (
        put(
            school_results, assessment, [mark(student, "70")], reason="Register corrected"
        ).status_code
        == 409
    )
    assert (
        put(school_results, assessment, [mark(student, "70", expectedRevision=1)]).status_code
        == 422
    )
    corrected = put(
        school_results,
        assessment,
        [mark(student, "70", expectedRevision=1)],
        reason="School register transcription corrected",
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["results"][0]["revision"] == 2
    history = school_results.http.get(f"/api/v1/school-assessments/{assessment}/history").json()[
        "revisions"
    ]
    assert len(history) == 2
    latest = next(row for row in history if row["revision"] == 2)
    assert latest["previous"]["mark"] == "65.000"
    assert latest["current"]["mark"] == "70.000"
    assert latest["actorUserId"] == str(school_results.ids["teacher"])


@pytest.mark.parametrize("invalid", ["101", "-1", "NaN", "Infinity"])
def test_invalid_mark_rejects_whole_batch(school_results, invalid):
    assessment = create(school_results)
    response = put(
        school_results,
        assessment,
        [
            mark(school_results.students[0], "50"),
            mark(school_results.students[1], invalid),
        ],
    )
    assert response.status_code == 422
    body = school_results.http.get(f"/api/v1/school-assessments/{assessment}/results").json()
    assert body["results"] == []


def test_unassigned_staff_and_learner_cannot_read_or_write(school_results):
    assessment = create(school_results)
    school_results.principal["value"] = AuthPrincipal(
        user_id=school_results.ids["other_teacher"], role="teacher", session_id=uuid4()
    )
    response = school_results.http.get(f"/api/v1/school-assessments/{assessment}/results")
    assert response.status_code == 404
    school_results.principal["value"] = AuthPrincipal(
        user_id=school_results.students[0], role="student", session_id=uuid4()
    )
    assert put(school_results, assessment, [mark(school_results.students[0])]).status_code == 403
    assert (
        school_results.http.get(f"/api/v1/school-assessments/{assessment}/history").status_code
        == 403
    )


def test_result_students_must_belong_to_assessment_class(school_results):
    assessment = create(school_results)
    response = put(
        school_results,
        assessment,
        [
            mark(school_results.students[0]),
            mark(school_results.outsider),
        ],
    )
    assert response.status_code == 422
    assert (
        school_results.http.get(f"/api/v1/school-assessments/{assessment}/results").json()[
            "results"
        ]
        == []
    )


def test_oversight_admin_can_manage_school_results_but_senco_mask_alone_cannot(school_results):
    assessment = create(school_results)
    oversight, senco = uuid4(), uuid4()

    async def seed():
        async with school_results.sessions.begin() as session:
            session.add_all(
                [
                    User(
                        id=user_id,
                        school_id=school_results.ids["school"],
                        role=role,
                        status="active",
                        auth_method="email_password",
                        first_name="Admin",
                        email_confirmed_at=datetime.now(UTC),
                    )
                    for user_id, role in ((oversight, "other_admin"), (senco, "senco_admin"))
                ]
            )
            await session.flush()
            administrator = Admin(user_id=oversight, school_id=school_results.ids["school"])
            session.add(administrator)
            await session.flush()
            session.add(AdminScopeAssignment(admin_id=administrator.id, scope="oversight"))

    run(seed())
    school_results.principal["value"] = AuthPrincipal(
        user_id=oversight, role="other_admin", session_id=uuid4()
    )
    assert put(school_results, assessment, [mark(school_results.students[0])]).status_code == 200
    school_results.principal["value"] = AuthPrincipal(
        user_id=senco, role="senco_admin", session_id=uuid4()
    )
    assert school_results.http.get(f"/api/v1/school-assessments/{assessment}").status_code == 403


def test_class_assignment_does_not_cross_the_school_boundary(school_results):
    assessment = create(school_results)

    async def move_teacher():
        async with school_results.sessions.begin() as session:
            school = School(
                name="Other school",
                school_code=uuid4().hex[:8],
                school_url_slug=uuid4().hex,
                auth_method="email_password",
            )
            session.add(school)
            await session.flush()
            teacher = await session.get(User, school_results.ids["teacher"])
            teacher.school_id = school.id

    run(move_teacher())
    response = school_results.http.get(f"/api/v1/school-assessments/{assessment}/results")
    assert response.status_code == 404


def test_aggregate_suppresses_small_cohort_and_pairs_current_mastery(school_results):
    assessment = create(school_results)
    assert (
        put(
            school_results, assessment, [mark(value) for value in school_results.students[:4]]
        ).status_code
        == 200
    )
    assert report(school_results)["assessments"] == [
        {"suppressed": True, "withheldLabel": "Too few to report"}
    ]
    assert (
        put(school_results, assessment, [mark(school_results.students[4], "80")]).status_code == 200
    )
    (row,) = report(school_results)["assessments"]
    assert row["scoredMeanMark"] == 68
    assert row["comparison"]["basis"] == "current_mastery_not_assessment_date"
    assert row["comparison"]["concepts"][0]["levels"]["knowing_and_understanding"]["reached"] == 5
    serialized = str(row)
    assert all(str(student) not in serialized for student in school_results.students)


def test_synthetic_participants_and_schools_are_excluded(school_results):
    assessment = create(school_results)
    assert (
        put(
            school_results, assessment, [mark(value) for value in school_results.students]
        ).status_code
        == 200
    )

    async def flag_students():
        async with school_results.sessions.begin() as session:
            await session.execute(
                update(User).where(User.id.in_(school_results.students[:2])).values(synthetic=True)
            )

    run(flag_students())
    assert report(school_results)["assessments"] == [
        {"suppressed": True, "withheldLabel": "Too few to report"}
    ]

    async def flag_school():
        async with school_results.sessions.begin() as session:
            await session.execute(
                update(School)
                .where(School.id == school_results.ids["school"])
                .values(synthetic=True)
            )

    run(flag_school())
    assert report(school_results)["assessments"] == []


def test_mixed_small_status_and_mastery_cells_withhold_whole_partitions(school_results):
    assessment = create(school_results)
    assert (
        put(
            school_results,
            assessment,
            [
                *[mark(student) for student in school_results.students[:5]],
                {"studentId": str(school_results.students[5]), "status": "absent"},
            ],
        ).status_code
        == 200
    )
    assert report(school_results)["assessments"] == [
        {"suppressed": True, "withheldLabel": "Too few to report"}
    ]
    assert (
        put(
            school_results,
            assessment,
            [mark(school_results.students[5], expectedRevision=1)],
            reason="Attendance corrected",
        ).status_code
        == 200
    )

    async def change_mastery():
        async with school_results.sessions.begin() as session:
            await session.execute(
                update(StudentConceptLevelMastery)
                .where(
                    StudentConceptLevelMastery.student_id == school_results.students[5],
                    StudentConceptLevelMastery.concept_id == school_results.ids["concept"],
                )
                .values(mastery_probability=0.4)
            )

    run(change_mastery())
    (row,) = report(school_results)["assessments"]
    assert row["statusCounts"] == {"scored": 6}
    assert row["comparison"]["concepts"] == [
        {"suppressed": True, "withheldLabel": "Too few to report"}
    ]


def test_existing_results_remain_correctable_after_same_school_class_move(school_results):
    assessment = create(school_results)
    student = school_results.students[0]
    assert put(school_results, assessment, [mark(student)]).status_code == 200

    async def move_class():
        async with school_results.sessions.begin() as session:
            school_class = Class(school_id=school_results.ids["school"], name="Next class")
            session.add(school_class)
            await session.flush()
            await session.execute(
                delete(StudentClassEnrollment).where(StudentClassEnrollment.student_id == student)
            )
            session.add(StudentClassEnrollment(student_id=student, class_id=school_class.id))

    run(move_class())
    corrected = put(
        school_results,
        assessment,
        [mark(student, "75", expectedRevision=1)],
        reason="Original class register corrected after class move",
    )
    assert corrected.status_code == 200, corrected.text
    new_assessment = create(school_results)
    assert put(school_results, new_assessment, [mark(student)]).status_code == 422


def test_immutable_history_and_due_retention_erases_marks(school_results):
    assessment = create(school_results)
    student = school_results.students[0]
    assert put(school_results, assessment, [mark(student)]).status_code == 200

    async def scenario():
        with pytest.raises(DBAPIError, match="immutable"):
            async with school_results.sessions.begin() as session:
                await session.execute(
                    update(SchoolAssessmentResultRevision)
                    .where(SchoolAssessmentResultRevision.student_id == student)
                    .values(reason="Silent correction")
                )
        async with school_results.sessions.begin() as session:
            user = await session.get(User, student)
            user.status = "deactivated"
            user.deactivated_at = datetime.now(UTC) - timedelta(days=200)
            await session.flush()
            session.add(
                LearnerPurgeReceipt(
                    student_id=student,
                    school_id=user.school_id,
                    subject_digest=uuid4().hex * 2,
                    status="pending",
                    object_paths=[],
                    counts={},
                )
            )
            await session.flush()
            from nevo.retention.purge import delete_learner_records

            counts = await delete_learner_records(session, user)
            assert counts["school_assessment_results"] == 1
            assert counts["school_assessment_result_revisions"] == 1
        async with school_results.sessions() as session:
            assert (
                await session.scalar(
                    select(SchoolAssessmentResult.id).where(
                        SchoolAssessmentResult.student_id == student
                    )
                )
                is None
            )

    run(scenario())
