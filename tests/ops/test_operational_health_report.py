"""Current operational records cannot establish worker uptime or screen views."""

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from nevo.ops import operational_health_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 4, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def assembled(beats=(), latest=None, jobs=(), queue=(), **options):
    return report._assemble(
        list(beats),
        latest,
        list(jobs),
        list(queue),
        **{"since": SINCE, "until": UNTIL, "as_of": AS_OF, "route": "all", "class_id": None}
        | options,
    )


def job(**options):
    return {
        "name": "retention.anonymise",
        "state": "failed",
        "started": AS_OF - timedelta(minutes=4),
        "finished": AS_OF - timedelta(minutes=3),
        **options,
    }


def queued(**options):
    return {
        "route": "individual",
        "kind": "audio",
        "state": "processing",
        "created": AS_OF - timedelta(hours=2),
        "lease": AS_OF - timedelta(minutes=1),
        **options,
    }


def test_missing_keepalive_is_not_uptime_or_worker_health():
    body = assembled()
    keepalive = body["health"]["databaseKeepalive"]
    assert keepalive["daysWithRecordedWrite"] == 0
    assert keepalive["daysWithoutRecordedWrite"] == 3
    assert keepalive["current"]["ageSeconds"] is None
    assert body["health"]["workerHeartbeats"] == {"status": "not_collected", "workers": None}
    assert "not uptime" in keepalive["basis"]
    assert body["health"]["endpointServiceLevels"]["errorRate"] is None
    assert body["health"]["deploymentCorrelation"]["timeline"] is None


def test_daily_writes_deduplicate_and_current_snapshot_is_separate_from_old_period():
    rows = [{"at": SINCE}, {"at": SINCE + timedelta(hours=2)}, {"at": UNTIL}]
    body = assembled(beats=rows, latest=AS_OF - timedelta(hours=1))
    keepalive = body["health"]["databaseKeepalive"]
    assert keepalive["daysWithRecordedWrite"] == 1
    assert keepalive["daysWithoutRecordedWrite"] == 2
    assert keepalive["days"][0] == {"date": "2026-12-01", "writeRecorded": True}
    assert keepalive["current"]["ageSeconds"] == 3600
    assert keepalive["scope"] == "platform_global"


def test_future_periods_are_not_zero_activity_and_current_records_remain_dated():
    body = assembled(
        since=AS_OF + timedelta(days=1),
        until=AS_OF + timedelta(days=7),
        latest=AS_OF - timedelta(hours=1),
        jobs=[job()],
        queue=[queued()],
    )
    assert body["observedUntil"] == AS_OF.isoformat()
    keepalive = body["health"]["databaseKeepalive"]
    assert keepalive["status"] == "awaiting_period"
    assert keepalive["daysWithRecordedWrite"] is None
    assert keepalive["days"] == []
    assert keepalive["current"]["ageSeconds"] == 3600
    assert body["health"]["scheduledJobs"]["status"] == "current_snapshot"
    assert body["health"]["deferredMedia"]["status"] == "current_snapshot"


def test_future_cutoff_does_not_create_future_daily_zero_records():
    body = assembled(as_of=SINCE + timedelta(hours=1))
    assert len(body["health"]["databaseKeepalive"]["days"]) == 1
    assert body["observedUntil"] == (SINCE + timedelta(hours=1)).isoformat()


def test_calendar_days_and_output_boundaries_are_utc():
    offset = timezone(timedelta(hours=1))
    body = assembled(since=SINCE.astimezone(offset), until=UNTIL.astimezone(offset))
    assert body["from"] == SINCE.isoformat()
    assert body["until"] == UNTIL.isoformat()
    assert body["health"]["databaseKeepalive"]["days"][0]["date"] == "2026-12-01"


def test_arbitrary_job_names_states_and_diagnostics_are_never_published():
    secret = "private pupil name or error details"
    body = assembled(
        jobs=[
            job(name=secret, state=secret, last_error=secret, last_summary=secret),
            job(state=secret, last_error=secret, last_summary=secret),
        ]
    )
    result = body["health"]["scheduledJobs"]
    assert result["otherRecordedJobDefinitions"] == 1
    assert len(result["jobs"]) == 1
    assert result["jobs"][0]["state"] == "unknown"
    assert result["jobs"][0]["secondsSinceLastFinish"] == 180
    assert result["executionHistory"] is None
    assert secret not in json.dumps(body)


def test_future_job_timestamps_do_not_establish_a_finished_job():
    body = assembled(jobs=[job(finished=AS_OF + timedelta(minutes=1))])
    row = body["health"]["scheduledJobs"]["jobs"][0]
    assert row["lastFinishedAt"] is None
    assert row["secondsSinceLastFinish"] is None


def test_queue_leases_keep_expired_missing_and_valid_distinct():
    body = assembled(
        queue=[
            queued(),
            queued(lease=None),
            queued(lease=AS_OF + timedelta(minutes=5)),
            queued(state="failed", lease=None),
        ]
    )
    routes = body["health"]["deferredMedia"]["routes"]
    rows = next(row["groups"] for row in routes if row["route"] == "individual")
    processing = next(row for row in rows if row["state"] == "processing")
    assert processing["jobs"] == 3
    assert processing["expiredProcessingLeases"] == 1
    assert processing["processingWithoutLease"] == 1
    assert processing["oldestAgeSeconds"] == 7200
    failed = next(row for row in rows if row["state"] == "failed")
    assert failed["expiredProcessingLeases"] == failed["processingWithoutLease"] == 0


def test_class_filter_withholds_queue_without_hiding_platform_global_records():
    body = assembled(queue=[queued()], class_id=uuid4(), route="school", jobs=[job()])
    queue = body["health"]["deferredMedia"]
    assert queue["status"] == "class_attribution_unavailable"
    assert queue["routes"] == [{"route": "school", "groups": []}]
    assert body["health"]["scheduledJobs"]["scope"] == "platform_global"
    assert body["health"]["databaseKeepalive"]["scope"] == "platform_global"
    assert "ignore product/cohort filters" in body["coverage"]["platformGlobalFilters"]


def test_queue_does_not_publish_raw_kind_state_or_future_rows():
    secret = "private raw value"
    body = assembled(
        queue=[queued(kind=secret, state=secret), queued(created=AS_OF + timedelta(1))]
    )
    result = body["health"]["deferredMedia"]["routes"][0]["groups"]
    assert result[0]["kind"] == "other"
    assert result[0]["state"] == "unknown"
    assert result[0]["jobs"] == 1
    assert secret not in json.dumps(body)


def test_navigation_and_crash_logs_do_not_become_screen_analytics():
    result = assembled()["navigation"]
    assert result["status"] == "not_collected"
    for key in (
        "screenViews",
        "screenSequences",
        "repeatScreenUse",
        "exits",
        "lessonEntryPoints",
        "unusedScreens",
        "unreachableScreens",
    ):
        assert result[key] is None
    assert result["clientErrors"] == {"status": "external_logs_only", "counts": None}


class Session:
    def __init__(self, sources=None):
        self.sources = list(sources if sources is not None else [[], [{"at": None}], [], []])
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        rows = self.sources.pop(0)
        return type(
            "Result", (), {"mappings": lambda _: type("Mappings", (), {"all": lambda _: rows})()}
        )()


async def test_queries_limit_each_source_and_do_not_read_private_columns():
    session = Session()
    await report.build_operational_health_report(session, since=SINCE, until=UNTIL)
    assert len(session.queries) == 4
    sql = "\n".join(
        str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for query in session.queries
    )
    for forbidden in (
        "last_error",
        "last_summary",
        "payload",
        "result",
        "first_name",
        "failure_code",
    ):
        assert forbidden not in sql
    assert sql.count("LIMIT 20001") == 4
    assert "users.synthetic IS false" in sql
    assert "users_1.synthetic IS false" in sql
    assert "schools.synthetic IS false" in sql
    assert sql.count("retention_purged_at IS NULL") == 2


async def test_queue_query_filters_surviving_ownership_and_school():
    school_id = uuid4()
    session = Session()
    await report.build_operational_health_report(
        session, since=SINCE, until=UNTIL, route="school", school_id=school_id
    )
    sql = str(session.queries[-1].compile(compile_kwargs={"literal_binds": True}))
    assert str(school_id).replace("-", "") in sql.replace("-", "")
    assert "lessons.school_id" in sql
    assert "= 'school'" in sql


async def test_class_filter_avoids_querying_unattributable_queue():
    session = Session([[], [{"at": None}], []])
    await report.build_operational_health_report(
        session, since=SINCE, until=UNTIL, class_id=uuid4()
    )
    assert len(session.queries) == 3


async def test_row_limit_fails_instead_of_silently_truncating():
    session = Session([[{}] * (report.MAX_SOURCE_ROWS + 1)])
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_operational_health_report(session, since=SINCE, until=UNTIL)


@pytest.mark.parametrize(
    "since,until,route",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "private raw route"),
    ],
)
async def test_invalid_period_or_route_is_rejected(since, until, route):
    with pytest.raises(ValueError):
        await report.build_operational_health_report(
            Session(), since=since, until=until, route=route
        )


@pytest.fixture
def postgres():
    yield from postgres_fixture.__wrapped__()


@pytest.mark.integration
def test_real_sql_heartbeat_job_and_queue_scope(postgres):
    async def scenario():
        from nevo.db.models.account import School, User
        from nevo.db.models.content import ContentParseRun, Lesson, LessonSegment
        from nevo.db.models.deferred_media import DeferredLessonMedia
        from nevo.db.models.heartbeat import SystemHeartbeat
        from nevo.db.models.scheduled_job import ScheduledJobRun

        async with postgres.begin() as session:
            school = School(
                name="Private school", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex
            )
            synthetic_school = School(
                name="Private demo",
                school_code=uuid4().hex[:8],
                school_url_slug=uuid4().hex,
                synthetic=True,
            )
            session.add_all([school, synthetic_school])
            await session.flush()
            people = [
                User(
                    role="student",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    account_type="individual",
                    synthetic=demo,
                )
                for demo in (False, True)
            ]
            school_people = [
                User(
                    role="teacher",
                    auth_method="pin",
                    first_name="Private",
                    status="active",
                    school_id=group.id,
                )
                for group in (school, synthetic_school)
            ]
            purged = User(
                role="student",
                auth_method="pin",
                first_name="Purged private",
                status="active",
                account_type="individual",
                retention_purged_at=SINCE,
            )
            session.add_all([*people, *school_people, purged])
            await session.flush()
            for owner in [*people, *school_people, purged]:
                lesson = Lesson(
                    school_id=owner.school_id,
                    created_by_user_id=owner.id,
                    title="Private title",
                    source_type="text",
                    status="completed",
                )
                session.add(lesson)
                await session.flush()
                parse = ContentParseRun(
                    lesson_id=lesson.id, requested_by_user_id=owner.id, source_type="text"
                )
                session.add(parse)
                await session.flush()
                segment = LessonSegment(
                    lesson_id=lesson.id,
                    parse_run_id=parse.id,
                    segment_key="section",
                    sequence_order=1,
                    title="Private segment",
                    body="Private content",
                    content_type="explanatory_text",
                    available_modalities=["text"],
                )
                session.add(segment)
                await session.flush()
                session.add(
                    DeferredLessonMedia(
                        lesson_id=lesson.id,
                        segment_id=segment.id,
                        requested_by=owner.id,
                        kind="audio",
                        status="processing",
                        source_hash="test",
                        payload={"private": "content"},
                        created_at=SINCE,
                        lease_until=SINCE,
                    )
                )
            # A synthetic requester on a real-owned lesson must also be excluded.
            lesson = Lesson(
                school_id=None,
                created_by_user_id=people[0].id,
                title="Private title",
                source_type="text",
                status="completed",
            )
            session.add(lesson)
            await session.flush()
            parse = ContentParseRun(
                lesson_id=lesson.id, requested_by_user_id=people[0].id, source_type="text"
            )
            session.add(parse)
            await session.flush()
            segment = LessonSegment(
                lesson_id=lesson.id,
                parse_run_id=parse.id,
                segment_key="section",
                sequence_order=1,
                title="Private segment",
                body="Private content",
                content_type="explanatory_text",
                available_modalities=["text"],
            )
            session.add(segment)
            await session.flush()
            session.add(
                DeferredLessonMedia(
                    lesson_id=lesson.id,
                    segment_id=segment.id,
                    requested_by=people[1].id,
                    kind="audio",
                    status="processing",
                    source_hash="test",
                    payload={},
                    created_at=SINCE,
                )
            )
            session.add(SystemHeartbeat(beat_date=SINCE.date(), created_at=SINCE))
            session.add(
                ScheduledJobRun(
                    job_name="retention.anonymise",
                    last_status="failed",
                    created_at=SINCE,
                    last_started_at=SINCE,
                    last_finished_at=SINCE + timedelta(minutes=1),
                    last_error="Private error",
                    last_summary="Private summary",
                )
            )
            await session.flush()
            body = await report.build_operational_health_report(session, since=SINCE, until=UNTIL)
            queue = body["health"]["deferredMedia"]["routes"]
            assert (
                next(row for row in queue if row["route"] == "individual")["groups"][0]["jobs"] == 1
            )
            assert next(row for row in queue if row["route"] == "school")["groups"][0]["jobs"] == 1
            assert body["health"]["databaseKeepalive"]["daysWithRecordedWrite"] == 1
            assert body["health"]["scheduledJobs"]["jobs"][0]["state"] == "failed"
            assert "Private" not in json.dumps(body)
            assert str(people[0].id) not in json.dumps(body)
            filtered = await report.build_operational_health_report(
                session, since=SINCE, until=UNTIL, route="school", school_id=school.id
            )
            assert filtered["health"]["deferredMedia"]["routes"][0]["groups"][0]["jobs"] == 1
            assert filtered["health"]["databaseKeepalive"]["scope"] == "platform_global"
            other = await report.build_operational_health_report(
                session, since=SINCE, until=UNTIL, school_id=uuid4()
            )
            assert all(not row["groups"] for row in other["health"]["deferredMedia"]["routes"])

    asyncio.run(scenario())
