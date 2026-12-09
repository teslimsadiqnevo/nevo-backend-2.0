"""S21: the mastery read for staff, per learner and per year group, on a real database."""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


def _get(sessions, path, user_id, role):
    from nevo.api.auth import authenticated_principal
    from nevo.api.dependencies import database_session
    from nevo.api.mastery_read import router
    from nevo.domain.auth.entities import AuthPrincipal

    app = FastAPI()
    app.include_router(router)

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[database_session] = db
    app.dependency_overrides[authenticated_principal] = lambda: AuthPrincipal(
        user_id=user_id, role=role, session_id=uuid.uuid4()
    )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.get(path)

    return asyncio.run(go())


def _numbers(value):
    if isinstance(value, bool):
        return []
    if isinstance(value, int | float):
        return [value]
    if isinstance(value, dict):
        return [n for item in value.values() for n in _numbers(item)]
    if isinstance(value, list):
        return [n for item in value for n in _numbers(item)]
    return []


def _school_with(sessions, *, learners, year_group="JSS 2"):
    """A school, its admin, one class of learners in a year group, one concept."""

    from nevo.db.models.account import Class, School, StudentClassEnrollment, User
    from nevo.db.models.frontend_support import Concept

    async def run():
        async with sessions.begin() as session:
            school = School(
                name="S",
                school_code=uuid.uuid4().hex[:4].upper(),
                school_url_slug=f"s-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            admin = User(
                school_id=school.id,
                role="senco_admin",
                status="active",
                auth_method="email_password",
                email=f"a-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            children = [
                User(
                    school_id=school.id,
                    role="student",
                    status="active",
                    auth_method="pin",
                    login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
                )
                for _ in range(learners)
            ]
            school_class = Class(school_id=school.id, name="2A", year_group=f" {year_group} ")
            concept = Concept(name="mole_calculations", school_id=school.id)
            session.add_all([admin, school_class, concept, *children])
            await session.flush()
            session.add_all(
                StudentClassEnrollment(class_id=school_class.id, student_id=child.id)
                for child in children
            )
            return admin.id, [child.id for child in children], concept.id

    return asyncio.run(run())


def _levels(sessions, student_id, concept_id, rows, *, reading=None):
    """rows: engine level -> (probability, independent passes, supported, practice)."""

    from nevo.db.models.mastery import StudentConceptLevelMastery, StudentConceptMastery

    async def run():
        async with sessions.begin() as session:
            for level, (p, independent, supported, practice) in rows.items():
                session.add(
                    StudentConceptLevelMastery(
                        student_id=student_id,
                        concept_id=concept_id,
                        mastery_level=level,
                        mastery_probability=p,
                        independent_pass_count=independent,
                        supported_pass_count=supported,
                        practice_count=practice,
                    )
                )
            if reading is not None:
                session.add(
                    StudentConceptMastery(
                        student_id=student_id,
                        concept_id=concept_id,
                        mastery_probability_concept=0.5,
                        mastery_probability_reading=reading,
                        practice_count=3,
                    )
                )

    asyncio.run(run())


def test_a_teacher_sees_a_state_for_each_level_observed(me):
    _, _, sessions = me
    admin, (child, *_), concept = _school_with(sessions, learners=1)
    _levels(
        sessions,
        child,
        concept,
        {"knowledge": (0.82, 2, 0, 3), "application": (0.3, 0, 1, 2), "analysis": (0.2, 0, 0, 2)},
        reading=0.4,
    )

    response = _get(sessions, f"/api/v1/students/{child}/mastery", admin, "senco_admin")

    assert response.status_code == 200
    body = response.json()
    assert body["concepts"] == [
        {
            "conceptId": str(concept),
            "conceptName": body["concepts"][0]["conceptName"],
            "levels": {
                "knowing_and_understanding": "reached",
                "application": "working",
                "analysis_and_evaluation": "not",
            },
            "reading": "support",
        }
    ]
    assert _numbers(body) == []  # no probability, score or count


def test_a_level_never_observed_is_left_out_not_marked_not(me):
    _, _, sessions = me
    admin, (child, *_), concept = _school_with(sessions, learners=1)
    _levels(sessions, child, concept, {"knowledge": (0.3, 0, 0, 1)})

    concept_read = _get(sessions, f"/api/v1/students/{child}/mastery", admin, "senco_admin").json()[
        "concepts"
    ][0]

    assert concept_read["levels"] == {"knowing_and_understanding": "not"}
    assert "reading" not in concept_read


def test_reading_alone_still_shows_the_concept(me):
    _, _, sessions = me
    admin, (child, *_), concept = _school_with(sessions, learners=1)
    _levels(sessions, child, concept, {}, reading=0.9)

    concepts = _get(sessions, f"/api/v1/students/{child}/mastery", admin, "senco_admin").json()[
        "concepts"
    ]

    assert [(c["levels"], c["reading"]) for c in concepts] == [({}, "at")]


def test_a_child_cannot_read_the_staff_view(me):
    _, _, sessions = me
    _, (child, *_), _ = _school_with(sessions, learners=1)

    response = _get(sessions, f"/api/v1/students/{child}/mastery", child, "student")

    assert response.status_code == 403


def test_another_schools_learner_is_not_found(me):
    _, _, sessions = me
    _, (child, *_), _ = _school_with(sessions, learners=1)
    other_admin, _, _ = _school_with(sessions, learners=1)

    response = _get(sessions, f"/api/v1/students/{child}/mastery", other_admin, "senco_admin")

    assert response.status_code == 404


def test_a_year_group_is_counted_at_each_learners_highest_level(me):
    _, _, sessions = me
    admin, children, concept = _school_with(sessions, learners=6)
    reached = (0.9, 2, 0, 3)
    for child in children[:2]:
        _levels(sessions, child, concept, {"knowledge": reached})
    _levels(sessions, children[2], concept, {"knowledge": reached, "application": reached})
    for child in children[3:5]:
        _levels(sessions, child, concept, {"knowledge": (0.3, 0, 1, 2)})
    # A gap stops the climb: application without knowledge counts as not yet.
    _levels(sessions, children[5], concept, {"application": reached})

    body = _get(
        sessions,
        f"/api/v1/reports/year-groups/jss%202/concepts/{concept}/mastery",
        admin,
        "senco_admin",
    ).json()

    assert body["yearGroup"] == "jss 2"
    assert body["learnerCount"] == 6
    assert body["suppressed"] is False
    assert body["atLevel"] == {
        "knowing_and_understanding": 2,
        "application": 1,
        "analysis_and_evaluation": 0,
    }
    assert body["notYet"] == 3


def test_a_year_group_below_the_floor_is_withheld(me):
    _, _, sessions = me
    admin, children, concept = _school_with(sessions, learners=4)
    for child in children:
        _levels(sessions, child, concept, {"knowledge": (0.9, 2, 0, 3)})

    body = _get(
        sessions,
        f"/api/v1/reports/year-groups/JSS 2/concepts/{concept}/mastery",
        admin,
        "senco_admin",
    ).json()

    assert body["suppressed"] is True
    assert body["withheldLabel"] == "Too few to report"
    assert "atLevel" not in body and "notYet" not in body
    # S37: the real number under the floor is what suppression hides, and
    # the floor beside it would only invite working it out.
    assert "learnerCount" not in body
    assert "reportingFloor" not in body


def test_the_floor_is_on_children_with_data_not_on_any_one_count(me):
    """Lydia, 4 Dec: a row is withheld when fewer than five children in the
    year group have data for the concept; once it shows, every count shows,
    a three included. Enrolled children with no data do not lift a row over."""
    _, _, sessions = me
    admin, children, concept = _school_with(sessions, learners=9)
    for child in children[:4]:
        _levels(sessions, child, concept, {"knowledge": (0.9, 2, 0, 3)})
    path = f"/api/v1/reports/year-groups/jss%202/concepts/{concept}/mastery"

    four = _get(sessions, path, admin, "senco_admin").json()
    assert four["suppressed"] is True, "nine enrolled, four with data: withheld"

    _levels(sessions, children[4], concept, {"knowledge": (0.3, 0, 1, 2)})
    five = _get(sessions, path, admin, "senco_admin").json()
    assert five["suppressed"] is False
    assert five["learnerCount"] == 5
    assert five["atLevel"]["knowing_and_understanding"] == 4
    assert five["notYet"] == 1


def _teacher_of(sessions, school_admin_id, *, assign=True):
    """A teacher in the admin's school, assigned to its class unless told not."""

    from datetime import UTC, datetime

    from sqlalchemy import select

    from nevo.db.models.account import Class, User
    from nevo.db.models.teacher_assignment import TeacherClassAssignment
    from nevo.domain.teacher_assignments.vocabulary import (
        TeacherAssignmentRole,
        TeacherAssignmentSource,
    )

    async def run():
        async with sessions.begin() as session:
            admin = await session.get(User, school_admin_id)
            school_class = await session.scalar(
                select(Class).where(Class.school_id == admin.school_id)
            )
            teacher = User(
                school_id=admin.school_id,
                role="teacher",
                status="active",
                auth_method="email_password",
                email=f"t-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(teacher)
            await session.flush()
            if assign:
                session.add(
                    TeacherClassAssignment(
                        school_id=admin.school_id,
                        teacher_id=teacher.id,
                        class_id=school_class.id,
                        role=TeacherAssignmentRole.PRIMARY,
                        source=TeacherAssignmentSource.MANUAL,
                        assigned_at=datetime.now(UTC),
                    )
                )
            return teacher.id, school_class.id

    return asyncio.run(run())


def test_a_class_teacher_reads_every_pupils_levels_at_once(me):
    _, _, sessions = me
    admin, (first, second, third), concept = _school_with(sessions, learners=3)
    teacher, class_id = _teacher_of(sessions, admin)
    _levels(
        sessions,
        first,
        concept,
        {"knowledge": (0.82, 2, 0, 3), "application": (0.3, 0, 1, 2), "analysis": (0.2, 0, 0, 2)},
        reading=0.4,
    )
    _levels(sessions, second, concept, {"knowledge": (0.3, 0, 0, 1)})

    response = _get(sessions, f"/api/v1/classes/{class_id}/mastery", teacher, "teacher")

    assert response.status_code == 200
    body = response.json()
    assert body["classId"] == str(class_id)
    by_pupil = {s["studentId"]: s["concepts"] for s in body["students"]}
    # Every enrolled pupil appears, the one with no evidence with no concepts.
    assert set(by_pupil) == {str(first), str(second), str(third)}
    assert by_pupil[str(first)] == [
        {
            "conceptId": str(concept),
            "conceptName": by_pupil[str(first)][0]["conceptName"],
            "levels": {
                "knowing_and_understanding": "reached",
                "application": "working",
                "analysis_and_evaluation": "not",
            },
            "reading": "support",
        }
    ]
    assert [c["levels"] for c in by_pupil[str(second)]] == [{"knowing_and_understanding": "not"}]
    assert by_pupil[str(third)] == []
    assert _numbers(body) == []  # no probability, score or count


def test_a_teacher_of_another_class_is_forbidden(me):
    _, _, sessions = me
    admin, _, _ = _school_with(sessions, learners=1)
    _, class_id = _teacher_of(sessions, admin)
    stranger, _ = _teacher_of(sessions, admin, assign=False)

    response = _get(sessions, f"/api/v1/classes/{class_id}/mastery", stranger, "teacher")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "class_not_assigned"


def test_the_class_read_is_for_its_teacher_only(me):
    _, _, sessions = me
    admin, (child, *_), _ = _school_with(sessions, learners=1)
    _, class_id = _teacher_of(sessions, admin)
    other_admin, _, _ = _school_with(sessions, learners=1)
    other_teacher, _ = _teacher_of(sessions, other_admin)

    path = f"/api/v1/classes/{class_id}/mastery"
    assert _get(sessions, path, admin, "senco_admin").status_code == 403
    assert _get(sessions, path, child, "student").status_code == 403
    assert _get(sessions, path, other_teacher, "teacher").status_code == 404


def test_the_class_has_a_state_per_level_decided_here(me):
    """S60, L113: the class's own state per level per concept, decided by the
    engine and not added up in the app. More than half the pupils observed at
    a level reached it: reached. More than half not: not. Otherwise working.
    Reading the same way. Still no numbers."""

    _, _, sessions = me
    admin, (first, second, third), concept = _school_with(sessions, learners=3)
    teacher, class_id = _teacher_of(sessions, admin)
    reached, working, missed = (0.9, 2, 0, 3), (0.4, 1, 0, 2), (0.2, 0, 0, 2)
    _levels(
        sessions,
        first,
        concept,
        {"knowledge": reached, "application": working, "analysis": missed},
        reading=0.3,
    )
    _levels(sessions, second, concept, {"knowledge": reached, "application": missed}, reading=0.9)
    _levels(sessions, third, concept, {"knowledge": missed}, reading=0.3)

    body = _get(sessions, f"/api/v1/classes/{class_id}/mastery", teacher, "teacher").json()

    (summary,) = body["concepts"]
    assert summary["conceptId"] == str(concept)
    assert summary["levels"] == {
        "knowing_and_understanding": "reached",
        "application": "working",
        "analysis_and_evaluation": "not",
    }
    assert summary["reading"] == "support"
    assert _numbers(body) == []


# D09d, year-group counts (S122, Lydia's answers of 8 Dec).


def _another_year_group(sessions, admin_id, year_group, learners):
    from nevo.db.models.account import Class, StudentClassEnrollment, User

    async def run():
        async with sessions.begin() as session:
            admin = await session.get(User, admin_id)
            children = [
                User(
                    school_id=admin.school_id,
                    role="student",
                    status="active",
                    auth_method="pin",
                    login_identifier=f"NV-{uuid.uuid4().hex[:6]}",
                )
                for _ in range(learners)
            ]
            school_class = Class(school_id=admin.school_id, name=year_group, year_group=year_group)
            session.add_all([school_class, *children])
            await session.flush()
            session.add_all(
                StudentClassEnrollment(class_id=school_class.id, student_id=child.id)
                for child in children
            )
            return [child.id for child in children]

    return asyncio.run(run())


def test_every_year_group_is_a_row_counted_at_every_level_reached(me):
    _, _, sessions = me
    admin, children, concept = _school_with(sessions, learners=6, year_group="JSS 2")
    _another_year_group(sessions, admin, "JSS 10", 2)
    _another_year_group(sessions, admin, "jss 1", 0)
    reached = (0.9, 2, 0, 3)
    for child in children[:2]:
        _levels(sessions, child, concept, {"knowledge": reached}, reading=0.1)
    _levels(
        sessions,
        children[2],
        concept,
        {"knowledge": reached, "application": reached, "analysis": reached},
        reading=0.9,
    )
    for child in children[3:6]:
        _levels(sessions, child, concept, {"knowledge": (0.3, 0, 1, 2)})

    body = _get(
        sessions, f"/api/v1/reports/concepts/{concept}/year-groups", admin, "senco_admin"
    ).json()

    assert body["conceptId"] == str(concept)
    assert [row["yearGroup"] for row in body["rows"]] == ["jss 1", "JSS 2", "JSS 10"]
    jss1, jss2, jss10 = body["rows"]
    assert jss2 == {
        "yearGroup": "JSS 2",
        "suppressed": False,
        "counts": {
            # The child at analysis counts in all three.
            "knowingAndUnderstanding": 3,
            "application": 1,
            "analysisAndEvaluation": 1,
            "notYet": 3,
            "reading": 2,
        },
    }
    for withheld in (jss1, jss10):
        assert withheld == {
            "yearGroup": withheld["yearGroup"],
            "suppressed": True,
            "withheldLabel": "Too few to report",
        }


def test_no_data_anywhere_is_the_empty_state_and_an_empty_picker(me):
    _, _, sessions = me
    admin, _, concept = _school_with(sessions, learners=6)

    rows = _get(sessions, f"/api/v1/reports/concepts/{concept}/year-groups", admin, "senco_admin")
    picker = _get(sessions, "/api/v1/reports/concepts", admin, "senco_admin")

    assert rows.json()["rows"] == []
    assert picker.json() == {"concepts": []}


def test_the_picker_lists_concepts_a_child_has_data_on(me):
    _, _, sessions = me
    admin, children, concept = _school_with(sessions, learners=1)
    _levels(sessions, children[0], concept, {"knowledge": (0.3, 0, 1, 2)})

    body = _get(sessions, "/api/v1/reports/concepts", admin, "senco_admin").json()

    assert [item["conceptId"] for item in body["concepts"]] == [str(concept)]
    assert body["concepts"][0]["conceptName"]


def test_a_child_cannot_read_year_group_counts(me):
    _, _, sessions = me
    _, children, concept = _school_with(sessions, learners=1)

    for path in ("/api/v1/reports/concepts", f"/api/v1/reports/concepts/{concept}/year-groups"):
        assert _get(sessions, path, children[0], "student").status_code == 403
