"""Obligation reports preserve evidence boundaries and sensitive cohort privacy."""

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from nevo.ops import obligations_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 20, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def assembled(people=(), receipts=(), requests=(), consents=(), jobs=(), **options):
    return report.assemble_report(
        list(people),
        list(receipts),
        list(requests),
        list(consents),
        list(jobs),
        **({"since": SINCE, "until": UNTIL, "as_of": AS_OF} | options),
    )


def route(body, section="retention", name="school"):
    return next(row for row in body[section]["routes"] if row["route"] == name)


def persons(n=5, **options):
    return [{"student": uuid4(), "route": "school", "due": SINCE, **options} for _ in range(n)]


def requests(people, **options):
    return [
        {
            **person,
            "created": SINCE,
            "resolved": None,
            "state": "open",
            "kind": "withdraw_consent",
            **options,
        }
        for person in people
    ]


def consents(people, **options):
    return [
        {**person, "kind": "data_processing", "state": "withdrawn", "changed": SINCE, **options}
        for person in people
    ]


def receipts(n=5, **options):
    return [
        {
            "receipt": uuid4(),
            "route": "school",
            "state": "completed",
            "created": SINCE,
            "completed": SINCE + timedelta(hours=1),
            "counts": {"private_key": 2},
            **options,
        }
        for _ in range(n)
    ]


def test_empty_sources_are_not_verified_fulfilment_or_actual_transfers():
    body = assembled()
    assert route(body)["current"]["overdueNotPurged"] is None
    assert route(body, "rights")["verifiedFulfilment"] is None
    assert route(body, "rights")["deletionRequests"] is None
    assert body["consent"]["actualTransferEvents"] is None
    assert body["consent"]["automaticCrossBorderRequestEnabled"] is False
    assert body["incidentRegister"]["records"] is None


def test_retention_due_uses_real_current_due_dates_not_selected_history():
    body = assembled(persons(), until=SINCE + timedelta(days=1))
    current = route(body)["current"]
    assert current["scheduled"] == current["overdueNotPurged"] == 5
    assert current["oldestOverdueSeconds"] == (AS_OF - SINCE).total_seconds()


def test_small_complementary_due_partition_hides_all_current_counts():
    body = assembled(persons() + persons(1, due=AS_OF + timedelta(days=1)))
    assert route(body)["current"]["suppressed"] is True
    assert route(body)["current"]["scheduled"] is None
    assert route(body)["current"]["oldestOverdueSeconds"] is None


def test_retention_job_is_platform_latest_state_not_historical_success_or_complete_run_log():
    body = assembled(
        jobs=[
            {
                "state": "failed",
                "started": AS_OF - timedelta(hours=4),
                "finished": AS_OF - timedelta(hours=3),
                "runs": 12,
                "last_error": "PRIVATE",
            }
        ]
    )
    job = body["retention"]["latestJob"]
    assert job["scope"] == "platform_global" and job["status"] == "failed"
    assert job["hoursSinceLastFinish"] == 3
    assert job["staleAfterHours"] == 26 and job["executionHistory"] is None
    assert "PRIVATE" not in json.dumps(body)


def test_future_job_finish_is_not_recent_success_evidence():
    job = assembled(jobs=[{"state": "succeeded", "finished": AS_OF + timedelta(hours=1)}])[
        "retention"
    ]["latestJob"]
    assert job["lastFinishedAt"] is None and job["hoursSinceLastFinish"] is None


def test_receipts_created_and_completed_are_separate_timestamp_sets_and_no_payloads_escape():
    rows = receipts(created=SINCE - timedelta(days=1))
    body = assembled(receipts=rows)
    result = route(body)["receipts"]
    assert result["created"] == 0 and result["completed"] == 5
    assert result["removedRecords"] == 10
    encoded = json.dumps(body)
    assert "private_key" not in encoded and str(rows[0]["receipt"]) not in encoded


def test_bad_receipt_counts_do_not_become_zero_removed_rows():
    rows = receipts(counts={"secret": -1})
    assert route(assembled(receipts=rows))["receipts"]["removedRecords"] is None


def test_small_receipt_partition_hides_counts_and_removals():
    result = route(assembled(receipts=receipts(4)))["receipts"]
    assert result["suppressed"] is True
    assert result["completed"] is None and result["removedRecords"] is None


def test_class_scope_does_not_claim_unlinked_receipts_belong_to_class():
    result = route(assembled(receipts=receipts(), class_id=uuid4()))["receipts"]
    assert result["status"] == "class_attribution_unavailable" and result["completed"] is None


def test_recorded_request_resolution_is_not_proof_of_delivery_or_deletion():
    people = persons()
    body = assembled(
        requests=requests(people, resolved=SINCE + timedelta(days=1), state="resolved")
    )
    result = route(body, "rights")
    assert result["period"]["requests"] == 5
    assert result["period"]["recordedResolvedByCutoff"] == 5
    assert result["current"]["recordedResolved"] == 5
    assert result["verifiedFulfilment"] is None and result["deadlineAt"] is None
    assert result["deletionRequests"] is None


def test_current_request_waits_and_historical_cutoff_are_separate():
    people = persons()
    body = assembled(requests=requests(people, resolved=AS_OF, state="resolved"))
    result = route(body, "rights")
    assert result["period"]["recordedResolvedByCutoff"] == 0
    assert result["period"]["withoutRecordedResolutionByCutoff"] == 5
    assert result["current"]["recordedResolved"] == 5


def test_small_requests_and_unknown_raw_request_types_stay_private():
    people = persons(4)
    body = assembled(requests=requests(people, kind="private authored request type"))
    result = route(body, "rights")
    assert result["period"]["requests"] is None
    assert result["current"]["oldestOpenSeconds"] is None
    assert "private authored" not in json.dumps(body)


def test_many_requests_from_one_person_do_not_clear_privacy_floor():
    person = persons(1)
    assert route(assembled(requests=requests(person) * 20), "rights")["period"]["requests"] is None


def test_consent_latest_change_is_separate_from_current_state_and_transfer_log():
    body = assembled(consents=consents(persons()))
    result = route(body, "consent")
    assert result["current"]["states"] == [
        {"consentType": "data_processing", "consentStatus": "withdrawn", "records": 5}
    ]
    assert result["period"]["latestWithdrawalsRecorded"] == 5
    assert body["consent"]["consentLinkedTransfers"] is None


def test_small_current_or_historical_consent_partition_hides_both_overlapping_families():
    rows = consents(persons()) + consents(persons(1), state="confirmed", changed=None)
    result = route(assembled(consents=rows), "consent")
    assert result["current"]["states"] == []
    assert result["period"]["latestWithdrawalsRecorded"] is None


def test_future_periods_wait_but_current_snapshots_remain_current():
    body = assembled(
        persons(),
        requests=requests(persons()),
        since=AS_OF + timedelta(days=1),
        until=AS_OF + timedelta(days=3),
    )
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    assert route(body)["current"]["overdueNotPurged"] == 5
    assert route(body)["receipts"]["completed"] is None
    assert route(body, "rights")["period"]["status"] == "awaiting_period"
    assert route(body, "rights")["current"]["openRequests"] == 5


def test_timestamp_boundaries_normalize_to_utc():
    zone = timezone(timedelta(hours=3))
    body = assembled(since=SINCE.astimezone(zone), until=UNTIL.astimezone(zone))
    assert body["from"] == SINCE.isoformat() and body["until"] == UNTIL.isoformat()


class Session:
    def __init__(self, sources=None):
        self.sources = iter(sources or [[] for _ in range(5)])
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        rows = next(self.sources)
        return type("Rows", (), {"mappings": lambda self: iter(rows)})()


async def test_bounded_queries_do_not_select_raw_payloads_or_contacts():
    session = Session()
    await report.build_obligations_report(session, since=SINCE, until=UNTIL)
    sql = "\n".join(str(query) for query in session.queries)
    assert len(session.queries) == 5
    assert "20001" not in sql  # limits are bound, not interpolated
    assert "parent_data_requests.reason" not in sql
    assert "subject_digest" not in sql and "object_paths" not in sql
    assert "last_error" not in sql and "last_summary" not in sql
    assert "retention_purged_at IS NULL" in sql and "synthetic IS false" in sql


async def test_class_scope_avoids_unattributable_receipt_query():
    session = Session()
    await report.build_obligations_report(session, since=SINCE, until=UNTIL, class_id=uuid4())
    assert len(session.queries) == 4


async def test_source_cap_rejects_truncated_reports():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_obligations_report(Session([[{}] * 20001]), since=SINCE, until=UNTIL)


@pytest.mark.parametrize(
    "since,until,route_name",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "private route"),
    ],
)
async def test_invalid_scope_is_rejected(since, until, route_name):
    with pytest.raises(ValueError):
        await report.build_obligations_report(Session(), since=since, until=until, route=route_name)


@pytest.fixture
def postgres():
    yield from postgres_fixture.__wrapped__()


@pytest.mark.integration
def test_real_sql_filters_scopes_and_preserves_unlinked_completed_receipts(postgres):
    async def scenario():
        from nevo.db.models.account import (
            Class,
            ConsentRecord,
            School,
            StudentClassEnrollment,
            User,
        )
        from nevo.db.models.product import ParentDataRequest
        from nevo.db.models.retention import LearnerPurgeReceipt
        from nevo.db.models.scheduled_job import ScheduledJobRun

        async with postgres.begin() as session:
            school = School(
                name="Private school", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex
            )
            other = School(name="Other", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex)
            session.add_all([school, other])
            await session.flush()
            klass = Class(school_id=school.id, name="Private class")
            parent = User(
                school_id=school.id,
                role="parent_guardian",
                auth_method="email_password",
                status="active",
                first_name="Private",
                last_name="Parent",
            )
            session.add_all([klass, parent])
            await session.flush()
            children = []
            for index in range(6):
                child = User(
                    school_id=school.id,
                    account_type="school",
                    role="student",
                    auth_method="pin",
                    status="active",
                    first_name="Private",
                    last_name="Child",
                    synthetic=index == 5,
                    retention_due_at=SINCE,
                )
                session.add(child)
                await session.flush()
                children.append(child)
                session.add_all(
                    [
                        StudentClassEnrollment(student_id=child.id, class_id=klass.id),
                        ParentDataRequest(
                            student_id=child.id,
                            parent_id=parent.id,
                            request_type="withdraw_consent",
                            status="open",
                            created_at=SINCE,
                        ),
                        ConsentRecord(
                            subject_user_id=child.id,
                            consent_type="data_processing",
                            status="pending",
                        ),
                    ]
                )
            for _ in range(5):
                session.add(
                    LearnerPurgeReceipt(
                        student_id=None,
                        school_id=school.id,
                        subject_digest=uuid4().hex + uuid4().hex,
                        status="completed",
                        created_at=SINCE,
                        completed_at=SINCE + timedelta(hours=1),
                        counts={"private_records": 2},
                    )
                )
            session.add(
                ScheduledJobRun(
                    job_name="retention.anonymise", last_status="succeeded", last_finished_at=AS_OF
                )
            )
            school_id, class_id = school.id, klass.id
        async with postgres() as session:
            body = await report.build_obligations_report(
                session, since=SINCE, until=UNTIL, route="school", school_id=school_id
            )
            assert route(body)["current"]["overdueNotPurged"] == 5
            assert route(body)["receipts"]["completed"] == 5
            assert route(body)["receipts"]["removedRecords"] == 10
            assert route(body, "rights")["period"]["withdrawals"] == 5
            assert route(body, "consent")["current"]["states"][0]["records"] == 5
            encoded = json.dumps(body)
            assert "Private" not in encoded and str(children[0].id) not in encoded
            class_body = await report.build_obligations_report(
                session, since=SINCE, until=UNTIL, route="school", class_id=class_id
            )
            assert route(class_body)["receipts"]["status"] == "class_attribution_unavailable"
            empty = await report.build_obligations_report(
                session, since=SINCE, until=UNTIL, school_id=other.id
            )
            assert route(empty)["current"]["overdueNotPurged"] is None
            assert empty["retention"]["latestJob"]["scope"] == "platform_global"

    asyncio.run(scenario())
