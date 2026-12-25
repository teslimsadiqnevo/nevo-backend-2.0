"""Operational runs, signup cohorts and current consent waits have distinct clocks."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from nevo.ops import pipeline_accounts_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

NOW = datetime(2026, 12, 24, tzinfo=UTC)
SINCE = NOW - timedelta(days=30)


class Session:
    def __init__(self, *sources):
        self.sources = iter(sources or [[] for _ in range(10)])
        self.statements = []

    async def execute(self, query):
        self.statements.append(query)
        rows = next(self.sources)
        return SimpleNamespace(mappings=lambda: iter(rows))


def people(n=5, **values):
    return [
        {
            "student": uuid4(),
            "route": "individual",
            "created_at": SINCE,
            "status": "active",
            "date_of_birth": date(2000, 1, 1),
            "first_lesson": SINCE + timedelta(hours=1),
            **values,
        }
        for _ in range(n)
    ]


def accounts(users=(), consents=(), invitations=(), outbox=(), guardians=(), holds=(), **values):
    return report._accounts(
        list(users),
        list(consents),
        list(invitations),
        list(outbox),
        list(guardians),
        list(holds),
        since=SINCE,
        cutoff=NOW,
        as_of=NOW,
        **values,
    )


def pipeline(timings=(), jobs=(), safety=(), paper=(), **values):
    return report._pipeline(
        list(timings),
        list(jobs),
        list(safety),
        list(paper),
        as_of=NOW,
        awaiting=False,
        class_scoped=False,
        **values,
    )


def timing(seconds=60, **values):
    return {
        "route": "individual",
        "outcome": "ready",
        "run_number": 1,
        "started_at": SINCE,
        "finished_at": SINCE + timedelta(seconds=seconds),
        "total_seconds": seconds,
        **values,
    }


def test_recorded_runs_are_not_unique_uploads_and_cancelled_runs_do_not_enter_ready_percentiles():
    body = pipeline(
        [
            timing(30),
            timing(90),
            timing(180, run_number=2),
            timing(900, outcome="cancelled"),
            timing(800, outcome="failed"),
        ]
    )["period"]
    assert body["finishedRuns"] == 5
    assert body["repeatRuns"] == body["cancelledRuns"] == body["failedRuns"] == 1
    assert body["readyRuns"] == 3
    assert body["readySeconds"] == {"count": 3, "p50": 90, "p90": 180, "p95": 180}
    assert body["readyWithin90Seconds"] == 2 and body["readyAbove90Seconds"] == 1
    assert body["dailyTotals"] == [
        {
            "day": SINCE.date().isoformat(),
            "finishedRuns": 5,
            "readyRuns": 3,
            "failedRuns": 1,
            "cancelledRuns": 1,
        }
    ]
    assert body["failureReasons"] is None


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), -1, True, "60"])
def test_unusable_duration_does_not_enter_90_second_comparison(value):
    body = pipeline([timing(total_seconds=value)])["period"]
    assert body["readyRuns"] == 1 and body["invalidTimingRuns"] == 1
    assert body["readySeconds"]["count"] is None
    assert body["readyWithin90Seconds"] is None


def test_clock_mismatch_is_unknown_instead_of_fast_preparation():
    body = pipeline([timing(total_seconds=1)])["period"]
    assert body["invalidTimingRuns"] == 1
    assert body["readySeconds"]["p50"] is None


def test_current_queue_is_not_limited_to_the_requested_period():
    body = pipeline(
        jobs=[
            {"status": "pending", "created_at": SINCE - timedelta(days=1)},
            {"status": "processing", "created_at": NOW - timedelta(hours=1)},
        ]
    )
    assert body["queueNow"]["waitingUploads"] == 1
    assert body["queueNow"]["processingUploads"] == 1
    assert body["queueNow"]["oldestWaitingSeconds"] == 31 * 86400
    assert body["period"]["finishedRuns"] is None


def test_class_filter_does_not_present_school_wide_uploads_as_class_activity():
    body = report._pipeline([], [], [], [], as_of=NOW, awaiting=False, class_scoped=True)
    assert body["period"]["status"] == "unavailable_class_attribution"
    assert body["queueNow"]["waitingUploads"] is None


def test_safety_disposition_is_current_review_state_and_never_raw_text():
    rows = [
        {
            "action": "block",
            "review_label": "false_positive",
            "reviewed_at": NOW,
            "reviewable": True,
        },
        {
            "action": "allow",
            "review_label": None,
            "reason": "private raw reason",
            "reviewed_at": None,
            "reviewable": True,
        },
    ]
    body = pipeline(safety=rows)["safety"]
    assert body["recordedEvents"] == 2 and body["heldEvents"] == 1
    assert body["reviewedEvents"] == body["pendingReview"] == 1
    assert body["dispositions"] == [{"disposition": "false_positive", "count": 1}]
    assert "private" not in json.dumps(body)


def test_typed_work_is_not_promoted_to_photo_capture_and_uses_its_own_floor():
    body = pipeline(paper=[{**row, "source": "typed_no_camera"} for row in people(4)])["paperWork"]
    assert body["status"] == "suppressed" and body["typedSubmissions"] is None
    body = pipeline(paper=[{**row, "source": "typed_no_camera"} for row in people()])["paperWork"]
    assert body["typedSubmissions"] == 5
    assert all(
        body[key] is None for key in ("photoSubmitted", "photoRead", "photoRefused", "photoSkipped")
    )


def test_photo_and_continue_without_photo_records_are_not_counted_as_typed_submissions():
    rows = [
        {**row, "source": source}
        for source in ("typed_no_camera", "photo", "no_photo")
        for row in people()
    ]
    assert pipeline(paper=rows)["paperWork"]["typedSubmissions"] == 5


def test_signup_funnel_uses_signup_cohort_and_first_observed_lesson():
    body = accounts(people() + people(created_at=SINCE - timedelta(days=1)))["signupFunnel"]
    assert body["signedUp"] == body["firstLessonObserved"] == 5
    assert body["noFirstLessonObserved"] == 0
    assert body["medianSecondsToFirstLesson"] == 3600


def test_signup_latency_median_uses_both_central_observations():
    users = people() + people(first_lesson=SINCE + timedelta(hours=3))
    assert accounts(users)["signupFunnel"]["medianSecondsToFirstLesson"] == 7200


def test_small_pending_complement_withholds_the_whole_funnel():
    body = accounts(people() + people(1, first_lesson=None))["signupFunnel"]
    assert body["status"] == "suppressed"
    assert body["signedUp"] is body["firstLessonObserved"] is None
    assert body["medianSecondsToFirstLesson"] is None


def test_current_holds_and_statuses_are_not_historical_funnel_transitions():
    users = people(status="deactivated")
    holds = [
        {**row, "state": "mismatch", "hold_reasons": ["date_gap_exceeds_two_years", "private text"]}
        for row in users
    ]
    current = accounts(users, holds=holds)["current"]
    assert current["deactivatedAccounts"] == current["ageMismatchHolds"] == 5
    assert current["holdReasons"] == [
        {"reason": "date_gap_exceeds_two_years", "count": 5},
        {"reason": "unclassified", "count": 5},
    ]
    assert "private" not in json.dumps(current)


def test_small_hold_reason_withholds_the_overlapping_account_family():
    users = people()
    holds = [
        {
            **row,
            "state": "mismatch",
            "hold_reasons": ["date_gap_exceeds_two_years"]
            if index
            else ["reconfirmation_required"],
        }
        for index, row in enumerate(users)
    ]
    body = accounts(users, holds=holds)["current"]
    assert body["learners"] is body["ageMismatchHolds"] is None
    assert body["holdReasons"] == []


def test_expired_revoked_and_answered_invitations_do_not_become_current_waits():
    users = people()
    live = [
        {**row, "accepted_at": None, "revoked_at": None, "expires_at": NOW + timedelta(days=1)}
        for row in users
    ]
    extra = (
        [{**row, "expires_at": NOW} for row in live]
        + [{**row, "revoked_at": NOW} for row in live]
        + [{**row, "accepted_at": NOW} for row in live]
    )
    body = accounts(users, invitations=live + extra)["consentInvitationsNow"]
    assert body["livePending"] == 5
    assert body["oldestPendingSeconds"] == 30 * 86400


def test_dispatch_record_is_not_inbox_delivery_and_small_failure_cells_are_withheld():
    rows = [{**row, "status": "sent"} for row in people()]
    body = accounts(outbox=rows)["consentOutboxNow"]
    assert body["sent"] == 5 and body["inboxDelivery"] is None
    rows += [{**people(1)[0], "status": "failed"}]
    assert accounts(outbox=rows)["consentOutboxNow"]["sent"] is None


def test_guardian_dormancy_uses_first_nomination_and_requires_both_consents():
    users = people(date_of_birth=date(2010, 1, 1))
    guardians = [
        {**row, "created_at": NOW - timedelta(days=20), "superseded_at": NOW - timedelta(days=1)}
        for row in users
    ]
    guardians += [
        {**row, "created_at": NOW - timedelta(days=1), "superseded_at": None} for row in users
    ]
    consents = [{**row, "status": "confirmed", "consent_type": "data_processing"} for row in users]
    body = accounts(users, consents=consents, guardians=guardians)["guardiansNow"]
    assert body["outstanding"] == body["dormant"] == 5
    assert body["notNominated"] == 0
    assert body["oldestOutstandingSeconds"] == 20 * 86400
    consents += [
        {**row, "status": "confirmed", "consent_type": "cross_border_transfer"} for row in users
    ]
    assert (
        accounts(users, consents=consents, guardians=guardians)["guardiansNow"]["outstanding"]
        is None
    )


def test_unknown_birth_date_is_not_assumed_adult_or_minor():
    body = accounts(people(date_of_birth=None))["guardiansNow"]
    assert body["unknownAge"] == 5 and body["outstanding"] == 0


def test_future_period_keeps_current_status_but_has_no_zero_funnel():
    users = people()
    body = report._accounts(
        users, [], [], [], [], [], since=NOW + timedelta(days=1), cutoff=NOW, as_of=NOW
    )
    assert body["signupFunnel"]["status"] == "awaiting_period"
    assert body["signupFunnel"]["signedUp"] is None
    assert body["current"]["learners"] == 5


async def test_query_boundaries_exclude_synthetic_purged_and_private_fields():
    session = Session()
    result = await report.build_pipeline_accounts_report(
        session, since=SINCE, until=NOW, route="individual"
    )
    assert len(session.statements) == 10
    compiled = [
        str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for query in session.statements
    ]
    assert all("20001" in sql for sql in compiled)
    assert "synthetic IS false" in compiled[0] and "retention_purged_at IS NULL" in compiled[0]
    assert "lesson_sessions.session_type = 'lesson'" in compiled[0]
    assert (
        "coalesce(consent_notification_outbox.student_id, consent_invitations.student_id)"
        in compiled[3]
    )
    selected = " ".join(sql.split("FROM")[0] for sql in compiled)
    assert (
        "destination" not in selected and "token_digest" not in selected and "email" not in selected
    )
    assert result["coverage"]["preparationBoundary"].startswith("each recorded run")


async def test_class_scoped_query_skips_unattributable_upload_sources():
    session = Session(*[[] for _ in range(8)])
    result = await report.build_pipeline_accounts_report(
        session, since=SINCE, until=NOW, class_id=uuid4()
    )
    assert len(session.statements) == 8
    assert result["routes"][0]["pipeline"]["queueNow"]["waitingUploads"] is None


async def test_row_cap_fails_instead_of_publishing_truncated_totals():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_pipeline_accounts_report(
            Session([{}] * (report.MAX_SOURCE_ROWS + 1)), since=SINCE, until=NOW
        )


@pytest.mark.parametrize(
    "since,until,route",
    [
        (NOW, SINCE, "all"),
        (SINCE.replace(tzinfo=None), NOW, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, NOW, "private"),
    ],
)
async def test_invalid_windows_and_route_are_refused(since, until, route):
    with pytest.raises(ValueError):
        await report.build_pipeline_accounts_report(
            Session(), since=since, until=until, route=route
        )


@pytest.fixture
def postgres():
    yield from postgres_fixture.__wrapped__()


@pytest.mark.integration
def test_real_sql_scopes_timing_routes_and_first_lesson_cohorts(postgres):
    async def scenario():
        from nevo.db.models.account import Class, School, StudentClassEnrollment, User
        from nevo.db.models.product import UploadJob, UploadTiming
        from nevo.db.models.signal_event import LessonSession
        from nevo.domain.accounts.vocabulary import AuthMethod, UserRole

        school_id, other_school, class_id = uuid4(), uuid4(), uuid4()
        users = []
        async with postgres.begin() as session:
            session.add_all(
                [
                    School(
                        id=school_id,
                        name="Reporting test school",
                        school_code=uuid4().hex[:8],
                        school_url_slug=uuid4().hex,
                        auth_method=AuthMethod.PIN,
                    ),
                    School(
                        id=other_school,
                        name="Other reporting school",
                        school_code=uuid4().hex[:8],
                        school_url_slug=uuid4().hex,
                        auth_method=AuthMethod.PIN,
                    ),
                ]
            )
            await session.flush()
            session.add(Class(id=class_id, school_id=school_id, name="Reporting test class"))
            await session.flush()
            for index in range(6):
                student = User(
                    id=uuid4(),
                    school_id=school_id,
                    role=UserRole.STUDENT,
                    account_type="school",
                    auth_method=AuthMethod.PIN,
                    login_identifier=f"learner-{index}",
                    created_at=SINCE,
                    date_of_birth=date(2010, 1, 1),
                    synthetic=index == 5,
                )
                session.add(student)
                users.append(student)
            await session.flush()
            for student in users:
                session.add(StudentClassEnrollment(student_id=student.id, class_id=class_id))
                session.add(
                    LessonSession(
                        id=uuid4(),
                        student_id=student.id,
                        lesson_id=uuid4(),
                        session_type="lesson",
                        started_at=SINCE + timedelta(hours=1),
                    )
                )
                job = UploadJob(
                    id=uuid4(),
                    school_id=school_id,
                    requested_by_id=student.id,
                    scope="class",
                    filename="private file.txt",
                    status="pending",
                    created_at=SINCE - timedelta(days=1),
                )
                session.add(job)
                await session.flush()
                session.add(
                    UploadTiming(
                        upload_id=job.id,
                        for_me=False,
                        synthetic=False,
                        kind="text",
                        outcome="ready",
                        run_number=1,
                        started_at=SINCE,
                        finished_at=SINCE + timedelta(seconds=60),
                        total_seconds=60,
                    )
                )
            session.add(
                UploadTiming(
                    for_me=True,
                    synthetic=False,
                    kind="text",
                    outcome="ready",
                    run_number=1,
                    started_at=SINCE,
                    finished_at=SINCE + timedelta(seconds=180),
                    total_seconds=180,
                )
            )
        async with postgres() as session:
            body = await report.build_pipeline_accounts_report(
                session, since=SINCE, until=NOW, school_id=school_id
            )
            row = next(row for row in body["routes"] if row["route"] == "school")
            assert row["accounts"]["signupFunnel"]["signedUp"] == 5
            assert row["accounts"]["signupFunnel"]["firstLessonObserved"] == 5
            assert row["pipeline"]["period"]["readyRuns"] == 5
            assert row["pipeline"]["queueNow"]["waitingUploads"] == 5
            assert row["pipeline"]["period"]["readySeconds"]["p90"] == 60
            encoded = json.dumps(body)
            assert "private file" not in encoded and str(users[0].id) not in encoded
            scoped = await report.build_pipeline_accounts_report(
                session, since=SINCE, until=NOW, class_id=class_id
            )
            assert (
                next(row for row in scoped["routes"] if row["route"] == "school")["pipeline"][
                    "period"
                ]["status"]
                == "unavailable_class_attribution"
            )
            other = await report.build_pipeline_accounts_report(
                session, since=SINCE, until=NOW, school_id=other_school
            )
            assert all(
                row["accounts"]["signupFunnel"]["signedUp"] is None for row in other["routes"]
            )
            unscoped = await report.build_pipeline_accounts_report(
                session, since=SINCE, until=NOW, route="individual"
            )
            assert unscoped["routes"][0]["pipeline"]["period"]["readyRuns"] == 1

    asyncio.run(scenario())
