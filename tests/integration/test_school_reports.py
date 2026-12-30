"""S94: what the school's reports say, and what they refuse to say."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from tests.integration.test_me_identity import URL
from tests.integration.test_onboarding_corrections_and_history import _app, _call, _school

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

NOW = datetime.now(UTC)


def _reports_app(sessions, admin_id, school_id):
    from nevo.api.frontend_unblockers import router as analytics
    from nevo.api.permissions import get_permission_service
    from nevo.api.reports import router as reports
    from nevo.permissions.repositories import SqlAlchemyPermissionRepository
    from nevo.permissions.service import PermissionService

    app = _app(sessions, admin_id, role="other_admin")
    app.include_router(reports)
    app.include_router(analytics)
    app.dependency_overrides[get_permission_service] = lambda: PermissionService(
        repository=SqlAlchemyPermissionRepository(sessions),
        invitation_tokens=None,
        password_hasher=None,
    )
    from nevo.school_analytics.repositories import SqlAlchemySchoolAnalyticsRepository
    from nevo.school_analytics.service import SchoolAnalyticsService

    app.state.school_analytics_service = SchoolAnalyticsService(
        repository=SqlAlchemySchoolAnalyticsRepository(sessions)
    )
    return app


@pytest.fixture
def school(me):
    """Twelve learners in JSS 1 (the first six start behind), two in JSS 2."""

    from nevo.db.models.account import Class, StudentClassEnrollment, User
    from nevo.db.models.content import Lesson
    from nevo.db.models.mastery_evidence import MasteryTransitionEvidence
    from nevo.db.models.permission import Admin, AdminScopeAssignment
    from nevo.db.models.signal_event import LessonSession

    _, _, sessions = me
    admin_id = _school(sessions)

    async def seed():
        async with sessions.begin() as session:
            admin = await session.get(User, admin_id)
            admin.email_verified_at = NOW
            row = Admin(school_id=admin.school_id, user_id=admin.id)
            session.add(row)
            await session.flush()
            session.add(AdminScopeAssignment(admin_id=row.id, scope="oversight"))
            lesson = Lesson(
                school_id=admin.school_id,
                title="Fractions",
                source_type="pdf",
                created_by_user_id=admin.id,
            )
            classes = [
                Class(
                    school_id=admin.school_id,
                    name=name,
                    year_group=year,
                    academic_session="2026/2027",
                )
                for name, year in (("JSS 1A", "JSS 1"), ("JSS 2A", "JSS 2"))
            ]
            session.add_all([lesson, *classes])
            await session.flush()
            for index in range(14):
                learner = User(
                    school_id=admin.school_id,
                    role="student",
                    status="active",
                    auth_method="pin",
                    first_name=f"Learner{index}",
                    login_identifier=f"NV-{uuid.uuid4().hex[:8]}",
                )
                session.add(learner)
                await session.flush()
                small = index >= 12
                session.add(
                    StudentClassEnrollment(student_id=learner.id, class_id=classes[small].id)
                )
                sitting = LessonSession(
                    id=uuid.uuid4(),
                    student_id=learner.id,
                    lesson_id=lesson.id,
                    started_at=NOW - timedelta(days=1),
                    completion_status="completed" if index % 2 else "in_progress",
                )
                session.add(sitting)
                await session.flush()
                behind = index < 6
                concept = uuid.uuid4()
                steps = (
                    [("not", "working"), ("working", "reached" if index < 3 else "working")]
                    if behind
                    else [("reached", "reached")]
                )
                for order, (before, after) in enumerate(steps):
                    session.add(
                        MasteryTransitionEvidence(
                            student_id=learner.id,
                            attempt_id=uuid.uuid4(),
                            lesson_id=lesson.id,
                            session_id=sitting.id,
                            concept_id=concept,
                            question_id="q",
                            source="lesson",
                            route="school",
                            school_id=admin.school_id,
                            class_ids=[],
                            synthetic=False,
                            occurred_at=NOW - timedelta(days=10 - order),
                            evidence_version=1,
                            question_version="1",
                            attempt_context={},
                            started_from_seed=False,
                            mastery_before={},
                            mastery_after={},
                            mastery_level="knowledge",
                            level_status="collected",
                            level_before={"state": before},
                            level_after={"state": after},
                            collection_context={},
                        )
                    )
            return admin.school_id

    school_id = asyncio.run(seed())
    return _reports_app(sessions, admin_id, school_id)


def test_the_learning_reports_for_a_year_group_and_never_a_small_one(school):
    read = _call(school, "GET", "/api/v1/reports/learning", params={"yearGroup": "jss 1"})
    assert read.status_code == 200, read.text
    body = read.json()
    baseline = body["fromTheStartToNow"]
    assert (baseline["secureAtStart"], baseline["secureNow"]) == (50, 75)
    assert body["depthOfUnderstanding"]["knowingAndUnderstanding"] == 75
    assert body["didItHold"]["state"] == "no_evidence"
    # The five who started furthest behind had nothing secure; the rest, 6 of 7.
    behind = body["furthestBehind"]
    assert (behind["restSecureAtStart"], behind["lowestSecureAtStart"]) == (86, 0)
    assert behind["gapAtStart"] == 86
    # S214: the gap is what the two shares leave, as rounded.
    assert behind["gapNow"] == behind["restSecureNow"] - behind["lowestSecureNow"] < 86

    small = _call(school, "GET", "/api/v1/reports/learning", params={"yearGroup": "JSS 2"}).json()
    assert small["fromTheStartToNow"] == {
        "state": "withheld",
        "withheldLabel": "Too few to report",
        "secureAtStart": None,
        "secureNow": None,
    }
    # A period that starts after the movement has none in it.
    late = {"yearGroup": "JSS 1", "from": (NOW - timedelta(days=2)).date().isoformat()}
    later = _call(school, "GET", "/api/v1/reports/learning", params=late).json()
    assert later["fromTheStartToNow"]["secureAtStart"] == 75


def test_the_reports_are_listed_and_each_exports(school):
    listed = _call(school, "GET", "/api/v1/reports").json()
    assert listed["ready"] is True
    keys = [item["key"] for item in listed["reports"]]
    assert keys == ["enrolment", "engagement", "class-activity", "learning-support"]
    for key in keys:
        made = _call(school, "GET", f"/api/v1/reports/{key}/export")
        assert made.status_code == 200 and made.content.startswith(b"%PDF"), key
        table = _call(school, "GET", f"/api/v1/reports/{key}/export", params={"format": "csv"})
        assert table.status_code == 200 and "Learner" not in table.text, key
    enrolled = _call(
        school, "GET", "/api/v1/reports/enrolment/export", params={"format": "csv"}
    ).text
    assert "JSS 1A,JSS 1,12,0,0,12,0" in enrolled and "Whole school,,14" in enrolled
    activity = _call(
        school,
        "GET",
        "/api/v1/reports/class-activity/export",
        params={"format": "csv", "from": "2020-01-01"},
    ).text
    assert "JSS 1A,JSS 1,12,6,50%" in activity
    assert "JSS 2A,JSS 2,Too few to report" in activity
    # A whole-school total less JSS 1A would be JSS 2A's figures.
    assert "Whole school" not in activity
    assert "Classes reported above,,12,6,50%" in activity
    assert _call(school, "GET", "/api/v1/reports/nothing/export").status_code == 404


def test_outcomes_by_week_and_year_group(school):
    whole = _call(school, "GET", "/api/analytics/outcomes", params={"interval": "week"}).json()
    [week] = whole["outcomes"]
    assert week["sessions"] == 14 and date.fromisoformat(week["period"]).weekday() == 0
    query = {"interval": "week", "yearGroup": "JSS 2"}
    [small] = _call(school, "GET", "/api/analytics/outcomes", params=query).json()["outcomes"]
    assert small["withheldLabel"] == "Too few to report" and small["sessions"] is None
    query["yearGroup"] = "JSS 1"
    [large] = _call(school, "GET", "/api/analytics/outcomes", params=query).json()["outcomes"]
    assert large["completionRate"] == 0.5 and large["sessions"] is None
    backwards = {"from": "2026-12-02", "to": "2026-12-01"}
    assert _call(school, "GET", "/api/analytics/outcomes", params=backwards).status_code == 422
