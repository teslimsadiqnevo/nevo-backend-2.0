"""A captured term artifact retains source boundaries, failure and privacy states."""

import asyncio
import json
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.ops import term_report as report
from nevo.ops.dashboard.shell import Period
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

postgres = postgres_fixture
PERIOD = Period(date(2026, 12, 1), date(2026, 12, 31))
BUILDERS = (
    "build_outcomes_report",
    "build_learning_experience_report",
    "build_product_operations_report",
    "build_money_obligations_report",
)
KEYS = ("outcomes", "learningExperience", "productOperations", "moneyObligations")
STAMP = "2026-12-25T08:00:00+00:00"


class Session:
    def __init__(self, rollback_error=None):
        self.rollbacks = 0
        self.rollback_error = rollback_error
        self.active = False
        self.tainted = False

    async def rollback(self):
        self.rollbacks += 1
        self.tainted = False
        if self.rollback_error:
            raise self.rollback_error


@pytest.fixture
def sources(monkeypatch):
    calls, payloads = [], []
    for index, name in enumerate(BUILDERS):
        payload = {
            "generatedAt": STAMP,
            "aggregate": {"status": "suppressed", "suppressed": True, "learners": None},
            "interpretation": ["Amounts are source-specific; unavailable is not zero."],
        }
        payloads.append(payload)

        async def builder(session, period, route, school_id, class_id, *, i=index, data=payload):
            assert not session.active and not session.tainted
            session.active = True
            calls.append((i, session, period, route, school_id, class_id))
            await asyncio.sleep(0)
            session.active = False
            return data

        monkeypatch.setattr(report, name, builder)
    monkeypatch.setattr(report, "expected_revision", lambda: "20261224_0202")
    return SimpleNamespace(calls=calls, payloads=payloads)


async def test_sources_are_sequential_and_receive_the_same_scope_and_session(sources):
    session, school, klass = Session(), uuid4(), uuid4()
    body = await report.build_term_report(session, PERIOD, "school", school, klass)
    assert [call[0] for call in sources.calls] == list(range(4))
    assert all(call[1:] == (session, PERIOD, "school", school, klass) for call in sources.calls)
    assert body["status"] == "sources_loaded"
    assert body["filters"] == {"route": "school", "schoolId": str(school), "classId": str(klass)}
    assert [row["key"] for row in body["sources"]] == list(KEYS)
    assert session.rollbacks == 0


async def test_capture_preserves_suppression_without_cross_source_totals(sources):
    body = await report.build_term_report(Session(), PERIOD)
    assert all(source["data"]["aggregate"]["learners"] is None for source in body["sources"])
    assert all(source["data"]["aggregate"]["suppressed"] for source in body["sources"])
    assert "totals" not in body and "combinedRevenue" not in body
    encoded = json.dumps(body, allow_nan=False)
    assert "source-specific" in encoded and "not zero" in encoded
    sources.payloads[0]["aggregate"]["learners"] = 4
    assert body["sources"][0]["data"]["aggregate"]["learners"] is None


async def test_every_spec_section_has_explicit_measurement_dependencies(sources):
    body = await report.build_term_report(Session(), PERIOD)
    assert [row["section"] for row in body["coverage"]] == list(range(1, 19))
    assert all(row["status"] in {"partial", "missing"} for row in body["coverage"])
    assert body["coverage"][16]["status"] == "missing"
    assert all(row["dependencies"] and row["availableEvidence"] for row in body["coverage"])
    assert body["status"] == "sources_loaded"  # Loading sources does not complete capture gaps.


async def test_manifest_separates_selected_period_and_source_cutoffs(monkeypatch, sources):
    sources.payloads[0]["mastery"] = {"snapshotAsOf": STAMP}
    sources.payloads[1]["affectScaffolds"] = {"coverage": {"observedUntil": STAMP}, "asOf": STAMP}
    monkeypatch.setenv("DEPLOY_COMMIT", "not-a-commit-or-a-place-for-private-text")
    monkeypatch.setenv("HEROKU_SLUG_COMMIT", "a" * 40)
    body = await report.build_term_report(Session(), PERIOD)
    assert body["period"]["untilExclusive"] == "2027-01-01T00:00:00+00:00"
    manifest = body["manifest"]
    assert manifest["codeCommit"] == "a" * 40
    assert manifest["expectedSchemaRevision"] == "20261224_0202"
    assert manifest["appliedSchemaRevision"] is None
    assert manifest["consistency"] == "sequential_reads_not_atomic_snapshot"
    assert "archive" in " ".join(body["limitations"]).lower()
    assert (
        next(row for row in manifest["sourceObservationWindows"] if row["component"] == "mastery")[
            "snapshotAsOf"
        ]
        == STAMP
    )
    assert (
        next(
            row
            for row in manifest["sourceObservationWindows"]
            if row["component"] == "affectScaffolds"
        )["observedUntil"]
        == STAMP
    )
    assert "private-text" not in json.dumps(body)


@pytest.mark.parametrize(
    "error,code",
    [
        (
            SQLAlchemyError("private database connection and user diagnostics"),
            "source_database_unavailable",
        ),
        (TimeoutError("private timing context"), "source_timeout"),
        (ValueError("report_row_limit_exceeded"), "source_row_limit_exceeded"),
        (
            HTTPException(422, detail={"code": "outcomes_report_too_large", "message": "private"}),
            "source_row_limit_exceeded",
        ),
        (
            HTTPException(503, detail={"code": "outcomes_evidence_temporarily_unavailable"}),
            "source_temporarily_unavailable",
        ),
    ],
)
async def test_partial_failures_are_unavailable_not_zero_and_rollback_precedes_next_source(
    monkeypatch, sources, error, code
):
    async def fail(session, *args):
        session.tainted = True
        raise error

    monkeypatch.setattr(report, BUILDERS[0], fail)
    session = Session()
    body = await report.build_term_report(session, PERIOD)
    assert body["status"] == "partial" and session.rollbacks == 1
    assert body["sources"][0]["data"] is None
    assert body["sources"][0]["errorCode"] == code
    assert [call[0] for call in sources.calls] == [1, 2, 3]
    assert body["coverage"][0]["status"] == "unavailable"
    assert "private" not in json.dumps(body)


async def test_wrapped_database_failure_is_classified_without_exposing_cause(monkeypatch, sources):
    async def fail(*args):
        raise HTTPException(
            503, detail={"code": "money_obligations_evidence_unavailable"}
        ) from SQLAlchemyError("private")

    monkeypatch.setattr(report, BUILDERS[-1], fail)
    body = await report.build_term_report(Session(), PERIOD)
    assert body["sources"][-1]["errorCode"] == "source_database_unavailable"
    assert "private" not in json.dumps(body)


async def test_failed_recovery_prevents_later_queries_on_a_tainted_session(monkeypatch, sources):
    async def fail(*args):
        raise SQLAlchemyError("private")

    monkeypatch.setattr(report, BUILDERS[0], fail)
    body = await report.build_term_report(Session(SQLAlchemyError("private rollback")), PERIOD)
    assert body["status"] == "unavailable" and not sources.calls
    assert [row["errorCode"] for row in body["sources"]][1:] == ["session_recovery_failed"] * 3


def test_capture_budget_leaves_time_for_the_http_response():
    assert 0 < report.QUERY_BUDGET_SECONDS + report.RECOVERY_BUDGET_SECONDS <= 25


async def test_combined_budget_skips_remaining_sources_and_returns_artifact(monkeypatch, sources):
    async def slow(*args):
        await asyncio.sleep(1)
        return {}

    monkeypatch.setattr(report, "QUERY_BUDGET_SECONDS", 0.01)
    monkeypatch.setattr(report, BUILDERS[0], slow)
    session = Session()
    body = await report.build_term_report(session, PERIOD)
    assert body["status"] == "unavailable" and not sources.calls
    assert body["sources"][0]["errorCode"] == "source_timeout"
    assert [row["errorCode"] for row in body["sources"]][1:] == ["report_budget_exhausted"] * 3
    assert session.rollbacks == 1


async def test_recovery_has_its_own_small_cleanup_budget(monkeypatch, sources):
    class SlowRecovery(Session):
        async def rollback(self):
            await asyncio.sleep(1)

    async def fail(*args):
        raise SQLAlchemyError("private")

    monkeypatch.setattr(report, "RECOVERY_BUDGET_SECONDS", 0.01)
    monkeypatch.setattr(report, BUILDERS[0], fail)
    body = await report.build_term_report(SlowRecovery(), PERIOD)
    assert body["status"] == "unavailable" and not sources.calls
    assert body["sources"][1]["errorCode"] == "session_recovery_failed"


@pytest.mark.parametrize(
    "error",
    [
        HTTPException(422, detail={"code": "invalid_period"}),
        HTTPException(401, detail="private"),
        HTTPException(503, detail={"code": "unexpected_configuration_contract"}),
        ValueError("unexpected_source_contract"),
    ],
)
async def test_control_errors_are_not_converted_into_partial_success(monkeypatch, sources, error):
    async def fail(*args):
        raise error

    monkeypatch.setattr(report, BUILDERS[0], fail)
    with pytest.raises(type(error)):
        await report.build_term_report(Session(), PERIOD)


@pytest.mark.parametrize("malformed", [None, [], {"invalid": float("nan")}])
async def test_malformed_source_payload_is_a_contract_error(monkeypatch, sources, malformed):
    async def invalid(*args):
        return malformed

    monkeypatch.setattr(report, BUILDERS[0], invalid)
    with pytest.raises(ValueError):
        await report.build_term_report(Session(), PERIOD)


@pytest.mark.parametrize(
    "period,route,school,klass",
    [
        (PERIOD, "unknown", None, None),
        (PERIOD, "individual", uuid4(), None),
        (PERIOD, "individual", None, uuid4()),
        (Period(date(2026, 12, 31), date(2026, 12, 1)), "all", None, None),
        (Period(date(2025, 1, 1), date(2026, 1, 2)), "all", None, None),
        (Period(date(9999, 12, 31), date(9999, 12, 31)), "all", None, None),
    ],
)
async def test_invalid_scope_is_rejected_before_any_source_read(
    sources, period, route, school, klass
):
    with pytest.raises(HTTPException) as failure:
        await report.build_term_report(Session(), period, route, school, klass)
    assert failure.value.status_code == 422 and not sources.calls


async def test_pending_data_changes_are_refused_without_flushing(sources):
    from nevo.db.models.account import User

    async with AsyncSession() as session:
        session.add(
            User(first_name="Private", last_name="Pending", role="student", auth_method="pin")
        )
        with pytest.raises(ValueError, match="report_session_has_pending_changes"):
            await report.build_term_report(session, PERIOD)
    assert not sources.calls


async def test_request_cancellation_is_not_swallowed_as_a_source_failure(monkeypatch, sources):
    entered = asyncio.Event()

    async def pending(*args):
        entered.set()
        await asyncio.sleep(10)
        return {}

    monkeypatch.setattr(report, BUILDERS[0], pending)
    task = asyncio.create_task(report.build_term_report(Session(), PERIOD))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not sources.calls


@pytest.mark.integration
def test_composed_report_reads_real_postgres_and_recovers_after_failed_sql(monkeypatch, postgres):
    async def fail(session, *args):
        await session.execute(text("SELECT 1 FROM nonexistent_term_report_test_table"))
        return {}

    monkeypatch.setattr(report, "build_learning_experience_report", fail)

    async def scenario():
        async with postgres() as session:
            body = await report.build_term_report(session, PERIOD)
            assert body["status"] == "partial"
            assert body["sources"][1]["errorCode"] == "source_database_unavailable"
            assert [row["status"] for row in body["sources"]] == [
                "available",
                "unavailable",
                "available",
                "available",
            ]
            json.dumps(body, allow_nan=False)
            assert await session.scalar(text("SELECT 1")) == 1

    asyncio.run(scenario())
